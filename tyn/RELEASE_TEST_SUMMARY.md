# Version 1.06 verification

The exact Version 1.06 source was independently tested offline against published Version 1.05 baseline `e4e76560eeaa6804380fcf545bad89276ae0d76c`.

- Focused engine, ownership, native qualification, dashboard and actuator precision regressions: **202 run, 200 passed, 2 skipped, 0 failed**.
- Full Python offline suite: **354 run, 352 passed, 2 skipped, 0 failed**. The skips are opt-in long-duration stress tests.
- Synthetic dashboard HTML-to-Node/SVG regression: passed (partial and missing streams, explicit zero, complete bins, SOC and reserve anchors).

From `tyn/`:

```sh
python3 -B -m unittest test_engine test_independent_safety test_native_qualification test_dashboard_two_chart test_fractional_actuator_precision test_observe_preview_and_transactions -q
python3 -B -m unittest discover -q
python3 -B -c "from dashboard import dashboard_html; print(dashboard_html('a'*32).decode())" | node test_dashboard_chart_render.js
```

The actuator regression covers rounding in either direction, two-decimal commands, inclusive ±0.01 readback, exact zero/mode, hard caps, independent heartbeat, invalid glide and verified DISARM. No Vo/Va or forecast calculation changes were made. The dashboard source and synthetic rendering were checked; full desktop/landscape browser rendering and live Home Assistant validation were unavailable. No hardware qualification is claimed.

Prior baseline Version 1.05 offline suite: 342 run, 340 passed, 2 skipped. Earlier live use of that version is not evidence of 1.06 operation.
