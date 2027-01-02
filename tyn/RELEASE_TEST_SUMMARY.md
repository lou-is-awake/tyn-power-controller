# Version 1.1.1 development verification

Source candidate based on published 1.1.0 development commit `6024225c70216895edb413641d8d99c66a691351`. This is offline qualification of the integrated source, not a stable release or a claim of live Home Assistant installation or physical commissioning.

## Results, 2 January 2027

- Full integrated Python regression suite: **470 run, 468 passed, 2 opt-in heartbeat stress tests skipped, 0 failed**.
- The two opt-in real-time 90-second heartbeat/SAFE stall tests were run separately: **2 passed, 0 failed**, 180.060 seconds. All 470 distinct Python tests passed.
- Focused dashboard backend/renderer contract and operational logging tests: **28 passed, 0 failed** (subset of the full suite).
- Dashboard HTML-to-Node/SVG and editor-flow regression: **passed**, including canonical decimal steps and values, staged edit behavior, draft tokens, local timestamp conversion in summer and winter, EV recurrence and no redundant dashboard banner.
- Native HTTP ingress and synthetic device tests cover curtailment staging, invalid input rejection, persistence and applied readback, automatic requalification retaining ARM, and advisory-only threshold evaluation after completed DISARM. No hardware commands issued.
- Operational logging tests cover same confirmed pair across DISARM/ARM, distinct manual outcome, actual Vo completion vs optional precompute, cached readbacks, bounded heartbeat summaries and parked state, queue backpressure and log-error isolation.
- Docker runtime-copy closure and staged fake startup: **passed** in the full Python suite; no container image was built or deployed.

From `tyn/`:

```sh
python3 -B -m unittest discover -q
TYN_LONG_SAFETY_STRESS=1 python3 -B -m unittest test_independent_safety.LongSafetyStress -q
python3 -B -m unittest test_dashboard_ui_revision test_operational_logging test_dashboard_backend_safety -q
python3 -B -c "from dashboard import dashboard_html; print(dashboard_html('a'*32).decode())" | node test_dashboard_chart_render.js
```

## Scope and limitations

All device/HA inputs and readbacks in these tests are synthetic; no physical actuation, deployment or live HA changes occurred. The prior 1.1.0 live development evaluation informed these changes; that is not acceptance of this candidate. An actual desktop/landscape render remains unverified in the available environment; Node and HTTP checks are not substitutes for a genuine browser review.

The candidate retains the 1.1.0 observer authority separation and recurring EV forecast behavior, adds editable ordinary-export curtailment (default one cent per kWh), hides the internal settings revision from UI while preserving concurrency guards, displays local clocks without timezone labels, removes the overview Up Next banner, and expands bounded diagnostic logging without changing the economic formulas or fixed hardware applicability.

The existing held-PV-zero reconstruction is retained; authoritative HA Recorder chart-history backfill after an app-only disconnect and actual rendered acceptance remain open (#8). Dashboard state-payload performance (#9), longer diagnostics retention and full outage/notification qualification (#1), the DST-edge one-time profile seed limitation and standalone AC meter requirement remain outside this iteration. Keep these limitations separate from validated changes.
