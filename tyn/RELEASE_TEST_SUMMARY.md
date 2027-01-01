# Version 1.03 verification

19 focused SOC proxy tests passed, including full, stationary SOC with a fresh native gateway metric, loss and recovery, invalid SOC, and no wake on a normal refresh. Prior verification retained below.

# Version 1.02 verification

Added a persisted Version 1.00 settings upgrade regression to the existing suite. The prior Version 1.01 verification is retained below.

# Version 1.01 offline verification

Baseline: public GitHub repository `https://github.com/lou-is-awake/tyn-power-controller`, exact commit `76766d7ef9b80f45bd2fa534fecc41ce6e0fc9a0`.

From `tyn/`:

```sh
python3 -B -m unittest test_health_warnings test_native_ev_meter test_native_lifecycle test_forecast_provider test_native_qualification test_independent_safety test_ha_app.HAAppTests.test_notify_transport_supports_entity_and_legacy_service_targets test_ha_app.HAAppTests.test_health_notifications_are_independent_of_legacy_ev_owner test_ha_app.HAAppTests.test_health_and_ev_notifications_reuse_existing_target test_ha_app.HAAppTests.test_ev_meter_bindings_are_optional_but_require_a_pair -q
```

Result: **116 run, 114 passed, 2 skipped**.

```sh
python3 -B -m unittest discover -q
```

Result: **325 run: 323 passed, 2 skipped**. The skips are opt-in long-duration stress tests.

The runtime missed-cycle regression also spans multiple ordinary price rollovers, intervals without a completed resolve, recovery only after a genuinely newer executor completion, and deliberate disarm. Expected-operation timing follows retained arm intent and controller availability; transient verified SAFE/rearm does not reset or clear it.

Acceptance regressions cover a synthetic EV meter delta with a held AC reading; unchanged positive power; true zero; unavailable/reset and delayed final meter reports; restart; plan overlap; optional no-meter household learning; load decomposition; runtime-derived completed Vo/Va slot timing; no-cycle warning after startup grace; read-only preview exclusion; warning recovery; readback-based sustained forced dispatch; reserve-recovery latch; independent health notifications and EV notification ownership; entity-target and legacy-service notification routes through a fake Supervisor; and no unintended control writes in these paths.

No Home Assistant runtime, physical device, broker, GitHub, installation, or live commissioning operation was performed. Notification routing was tested offline with a fake Supervisor only.

## Retained discovery migration

Version 1.00 source review confirms the optional publisher wrote retained `homeassistant/sensor/tyn_ev_power/config` discovery and non-retained `tyn/ev/state` power messages. No TYN EV energy discovery topic was published. Version 1.01 publishes neither. Existing installs with EV reporting disabled require no cleanup. For an install that enabled it, the operator runbook moves consumers to the independent native meter before separately clearing only the retained TYN power discovery. No broker write was performed.
