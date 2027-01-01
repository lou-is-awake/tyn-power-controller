# Version 1.08 verification

Version 1.08 source was tested offline against published Version 1.07 baseline `79398abc4cd9bfaf656d66a6b6cad6e43de23b4f`.

- Focused reconnect, warning, Recorder recovery, transaction and staged-package tests: **85 run, 85 passed, 0 skipped, 0 failed**.
- Full offline Python suite: **419 run, 417 passed, 2 skipped, 0 failed**. The skips are opt-in long-duration stress tests.
- Dashboard HTML-to-Node/SVG regression: passed.
- Explicit Docker runtime-copy closure and staged fake startup: passed.

From `tyn/`:

```sh
python3 -B -m unittest test_reconnect_and_watchdog test_authoritative_profile test_recorder_recovery test_recorder_recovery_apply test_recorder_history_transport test_pv_learning_retention test_observe_preview_and_transactions test_docker_stage test_ha_app.HAAppTests.test_cold_start_missing_zone_recovers_on_fresh_connection -q
python3 -B -m unittest discover -q
python3 -B -c "from dashboard import dashboard_html; print(dashboard_html('a'*32).decode())" | node test_dashboard_chart_render.js
```

The focused tests cover transient subscription failure and fresh recovery, retained ARM and DISARM authority, independent stalled-input and persistent-warning reporting, prior warning-schema compatibility, bounded Recorder evidence replay, cold-start missing geometry recovery and current diagnostic consistency, aligned daily source statistics (including daylight-saving boundaries and optional EV bindings), rollback, and rejection of invalid/incomplete evidence. The included tests use synthetic inputs and devices. No live installation, built container or current-release desktop/landscape browser review is claimed. Existing economic rules and independent safety gates are retained.
