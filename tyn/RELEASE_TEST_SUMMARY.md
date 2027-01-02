# Version 1.1.0 verification

Source candidate based on published Version 1.0.8 commit `13fbc63fd3bcf3f75622eb92c8c69d2ac4c41ec8`. This is offline qualification of the integrated source, not a claim of live Home Assistant installation or physical commissioning.

## Results, 2 January 2027

- Full Python regression suite: **461 run, 459 passed, 2 opt-in stress tests skipped, 0 failed**.
- The two opt-in real-time 90-second heartbeat stress tests were then run separately: **2 passed, 0 failed**, 180 seconds total. Thus all 461 distinct Python tests passed across the routine and opt-in runs.
- Focused observer, recurring EV, dashboard, native qualification, transactions, heartbeat retention and staged-runtime test bundle: **118 passed, 0 skipped, 0 failed** (subset of the full suite).
- Independent 500-cycle manual export/heartbeat stress on the integrated synthetic runtime: **500 passed, 0 unexpected SAFE revocations**. Barrier tests cover a heartbeat queued behind manual selection or DISARM, failed readback and genuine invalid automatic authorization.
- Dashboard HTML-to-Node/SVG and edit-flow regression: **passed**. Checks include unique DOM targets, decimal step markup, stable edited-field origin/value, shifted EV start options, stale token rejection, recurring diagnostic readback, real held-zero versus incomplete bins and active readback markup.
- Native HTTP ingress tests: **passed**. Recurring EV schedule stage/Apply and active readback, stale token rejection, invalid row rejection and idempotent repeated DISARM are tested end-to-end with an isolated fake gateway.
- Docker runtime-copy closure and staged fake startup: **passed** in the Python suite; no container image was built or deployed.

From `tyn/`:

```sh
python3 -B -m unittest discover -q
TYN_LONG_SAFETY_STRESS=1 python3 -B -m unittest test_independent_safety.LongSafetyStress -q
python3 -B -m unittest test_disarm_observer test_ev_weekly_schedule test_dashboard_backend_safety test_dashboard_ui_revision test_dashboard_two_chart test_observe_preview_and_transactions test_heartbeat_retention test_native_qualification test_docker_stage -q
python3 -B -c "from dashboard import dashboard_html; print(dashboard_html('a'*32).decode())" | node test_dashboard_chart_render.js
```

## Scope and limitations

All device/HA inputs and readbacks in these tests are synthetic; no hardware commands, live HA modifications, GitHub changes or physical commissioning were made. Full desktop/landscape browser review of the integrated candidate was attempted but could not be performed: the available headless browser executable was absent, the approved browser download failed, and the cloud browser could not reach the local test server. Rendered visual acceptance therefore remains open; Node rendering and HTTP contracts are not substitutes for a real browser check.

The runtime maintains data collection and advisory Vo/Va after verified DISARM, gates actuator scheduling and execution independently, preserves manual expiry/physical safeguards, and adds persistent enabled-by-day forecast-only recurring EV plans. Enabling a schedule does not start a charger. The existing economic formula, Sigenergy-specific mode contract, device bounds, and 31 native input roles (22 required, nine optional) are retained. No additional brand compatibility or support guarantee is implied.

The held-PV-zero chart correction uses existing valid native observation rows with complete quarter-minute evidence and no new chart writes. Real missing coverage stays missing. Full authoritative HA Recorder historical chart backfill after an app-only disconnect and actual rendered review remain open (#8). State-payload/backend performance (#9), full live outage/recovery notification qualification and longer persistent diagnostic history (#1), the DST-edge one-time profile seed limitation, and removal of the separate AC meter requirement are not addressed by this release. Keep these limitations distinct from the validated changes.
