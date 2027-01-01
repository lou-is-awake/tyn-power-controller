# Version 1.07 verification

Version 1.07 source was tested offline against published Version 1.06 baseline `d08c3c420d2297f60d327b3629f11b43a0cd1d05`.

- Focused heartbeat retention and database write regression tests: **12 run, 12 passed, 0 skipped, 0 failed**.
- Full Python offline suite: **366 run, 364 passed, 2 skipped, 0 failed**. The skips are opt-in long-duration stress tests.
- Unchanged dashboard HTML-to-Node/SVG regression: passed.

From `tyn/`:

```sh
python3 -B -m unittest test_heartbeat_retention test_db_write_tightening -q
python3 -B -m unittest discover -q
python3 -B -c "from dashboard import dashboard_html; print(dashboard_html('a'*32).decode())" | node test_dashboard_chart_render.js
```

The focused tests cover the rolling 72-hour process-local heartbeat window, duplicate and changed durable state, corrected price values and source timestamps, preservation of first-observation chart samples, telemetry gap correction, climate pruning retry after rollback, and saved settings and plan state across restart. No change was made to the Vo/Va model, dashboard, bindings, commissioning or ownership logic. The tests use synthetic inputs and devices; no live Home Assistant operation, hardware qualification or current-release container-image build or desktop/landscape browser review is claimed.
