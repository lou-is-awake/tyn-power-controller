# TYN Power Controller 1.0.0-beta.8 — backend boundary correction

## Scope

Beta 8 is a backend-only follow-up to the frozen Beta 7 source. The Dashboard HTML/CSS/JavaScript and all Vo/Va, physical, forecasting, executor and heartbeat economics are unchanged. It addresses release truthfulness, simulation route isolation, draft concurrency and the state payload collision found in the combined dashboard review.

## Corrections

1. `sim_step` is removed from capabilities for the production HA gateway and rejected again in the POST dispatcher unless the gateway is the isolated `Fake`. The check occurs before `Runtime.step`, so a crafted POST cannot invoke the simulation path against HA.
2. A release is reported complete only after `Controller.release()` has verified fresh SAFE readback. Success returns HTTP 200 with `status=safe_verified`, a disarmed execution state, and readback fields. Failed/unverified SAFE returns HTTP 503 with `accepted=false`, `completed=false`, `status=safe_pending`; cached device values are marked unverified and the state endpoint reports `SAFE pending · device state unverified`.
3. `/api/state` keeps `settings.fields` as the settings-form list. Executor readback is held in a separate `readback_fields` local. The response now separates `selected_intent` and Q1–Q4 from `execution`, including cached readback-match status; a recommendation no longer stands in for a command or verified device profile.
4. Settings drafts use an opaque optimistic token. The token is present at `settings.draft_token` and rotates on each successful stage, restore or apply. Stale draft writes return HTTP 409 and are not applied. The persisted active settings revision is also checked on stage and apply.

## Dashboard request contract for the frozen frontend

The existing browser form must copy the latest `GET ./api/state` value `settings.draft_token` into each draft mutation:

```json
{"action":"settings_stage","payload":{"key":"spike_threshold","value":1.2,"draft_token":"<latest settings.draft_token>"}}
{"action":"settings_apply","payload":{"draft_token":"<latest settings.draft_token>"}}
{"action":"settings_restore","payload":{"draft_token":"<latest settings.draft_token>"}}
{"action":"backup_glide","payload":{"enabled":true,"blocks":[{"start_local":"00:00","reserve_soc":10},{"start_local":"07:30","reserve_soc":10},{"start_local":"17:00","reserve_soc":10}],"draft_token":"<latest settings.draft_token>"}}
{"action":"sell_cutoff","payload":{"soc":20,"draft_token":"<latest settings.draft_token>"}}
{"action":"pv_model","payload":{"shading":true,"adaptive":true,"draft_token":"<latest settings.draft_token>"}}
```

Refresh state after each successful draft action before the next mutation, because the token rotates. A stale token receives HTTP 409 with `status=draft_conflict` and `refresh_state=true`; the client must refresh and must not retry the stale operation automatically. `sim_step` is not a production capability and direct requests to it are rejected when the gateway is not `Fake`.

## Focused evidence

Focused command from `tyn/`:

```text
python3 -B -m unittest test_dashboard_backend_safety -q
Ran 6 tests — OK
```

The six focused tests cover verified SAFE release, failed SAFE release with a forced fake profile still present, production-HA `sim_step` rejection with no additional service writes, `/api/state` after the synthetic `manual_dispatch self` path, stale stage/apply tokens and an HTTP 409 conflict. State JSON serialization is exercised with `allow_nan=false`.

Final affected-route regression command, also from `tyn/`:

```text
python3 -B -m unittest test_dashboard_backend_safety test_observe_preview_and_transactions test_dashboard_ingress_security -q
Ran 42 tests — OK
```

This includes the six new backend tests plus the existing preview/transaction and ingress suites. Expected error-path logs for injected snapshot and JSON-encoding failures were emitted; the tests passed.

No historical economics/replay was run. No live HA, real gateway, GitHub, deployment or production action was performed. This is not a release or commissioning claim. In the Beta 8 predecessor, the browser JavaScript was unchanged. The integrated RC1 frontend now sends these settings tokens. EV stage/commit/cancel use a separate token contract; see `RC1_INTEGRATION_EVIDENCE.md` and `BACKEND_STATE_CONTRACT.json` for the current API.
