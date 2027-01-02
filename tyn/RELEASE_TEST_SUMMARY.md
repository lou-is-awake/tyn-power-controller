# Version 1.1.2 development verification

Source candidate based on development commit `eb6fbd544e8075a19d6573ec7142e277170debab` (Version 1.1.1). This is offline qualification only. No Home Assistant writes, physical commissioning, GitHub writes, image build or release occurred.

## Correction

Automated SELL previously mapped the battery contribution to net grid export to the whole-ESS discharge ceiling. The bridge now preserves the separate grid-point export cap and leaves the whole-ESS ceiling at its configured site limit. The economic engine, reserve policy, manual export, spike and RATION_ESS mappings are unchanged. The Sigenergy Modbus register contract distinguishes the grid-point export and ESS discharge limits. This does not demonstrate local-load priority in the actual device firmware.

## Results, 2 January 2027

- Full Python regression suite (after version/documentation refresh): **472 run, 470 passed, 2 opt-in stress tests skipped, 0 failed**.
- Focused native bridge, qualification, dashboard UI/backend and logging tests: **47 passed** (subset of full suite).
- The new resolver/command/readback regression covers small sales, changing load including EV load, near-PCS-limit load, daytime PV, zero ESS sale and configured lower discharge/PCS caps. The original bridge fails four subcases; the corrected bridge passes all six. The Fake gateway validates commands and readbacks, not physical inverter power flow.
- Manual export, spike, zero-discharge RATION_ESS and curtailment behavior were tested separately.
- HTML-to-Node/SVG and editor-flow regression: **passed**.
- Opt-in heartbeat stress: **2 passed, 0 failed** (180.050 s); all 472 distinct Python tests passed.

From `tyn/`:

```sh
python3 -B -m unittest discover -q
TYN_LONG_SAFETY_STRESS=1 python3 -B -m unittest test_independent_safety.LongSafetyStress -q
python3 -B -m unittest test_native_bridge test_native_qualification test_dashboard_ui_revision test_operational_logging test_dashboard_backend_safety -q
python3 -B -c "from dashboard import dashboard_html; print(dashboard_html('a'*32).decode())" | node test_dashboard_chart_render.js
```

## Scope and limitations

Before physical acceptance, verify metered grid power, battery power and household load together during a small sale, including a change in household demand and a near-PCS-limit case. Actual grid export must not exceed the planned cap; where supply capacity is tight, local demand should be prioritised rather than importing power to sustain a sale. The available native register definitions and synthetic tests cannot establish this installed firmware's real behaviour. The engine's modeled PCS headroom may not include battery-to-home in both SELL routes; this was not changed without a demonstrated separate model defect. It does not change the independent hard PCS or discharge cap. No Vo/Va economic algorithm change is included.

The previous limitations remain: actual rendered desktop/landscape acceptance, HA Recorder chart-history backfill after app-only disconnect, dashboard state-payload performance, long diagnostics retention and full notification/outage qualification, DST-edge one-time profile seed and standalone AC meter requirement. See the preceding release and open issues for context.
