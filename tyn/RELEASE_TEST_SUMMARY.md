# Version 1.05 verification

Baseline: public GitHub repository `https://github.com/lou-is-awake/tyn-power-controller`, exact commit `e971d2404a0aead498def1e6afc369eb439ad447`.

Focused Q4, ownership, executor, and dashboard regressions:

```sh
python3 -B -m unittest test_engine test_independent_safety test_dashboard_two_chart -q
```

Result: **148 run, 146 passed, 2 skipped**. Synthetic cases cover dynamic cutoff plus five points; positive, zero, and clamped negative shortfall; unchanged PV across two-hour planned EV charging at several start times; chronological load service and recovery only after EV end; incomplete and fully covered but impossible horizons; Q4 as a subset of Q2; resolved-zero Q4 with expensive replacement and an independent Q2 stage flag; unresolved-only pure-Q2 fallback; EV end exactly at the final covered interval; preserved Q1–Q3 and Q2 price gates; durable DISARM and fresh-SOC change during a serialized sale; visible Q4 unavailable state; and SOC shading from NOW to forecast only.

Full offline suite:

```sh
python3 -B -m unittest discover -q
```

Result: **342 run, 340 passed, 2 skipped, 0 failed**. The skips are opt-in long-duration stress tests.

The standalone PV adaptive-state production-path regression passed **3/3** runs. Its assertion accounts for seven-decimal metadata rounding at each factor and seven-decimal output rounding; production forecast calculations are unchanged.

No Home Assistant runtime, physical device, broker, GitHub, installation, or live commissioning operation was performed. All Q4 and ownership data in tests is synthetic.

# Version 1.04 verification

Baseline: public GitHub repository `https://github.com/lou-is-awake/tyn-power-controller`, exact commit `e971d2404a0aead498def1e6afc369eb439ad447`.

Focused offline regressions:

```sh
python3 -B -m unittest test_retained_arm_recovery test_dashboard_backend_safety test_independent_safety test_health_warnings -q
```

Result: **79 run, 77 passed, 2 skipped**. Coverage includes manual authority through missing price pairs and rollover until its own expiry, verified DISARM with no later heartbeat/wake/shutdown writes after an external device change, failed final SAFE retry through verification, persisted release across restart with no SAFE replay, retained arm health timing, actual runtime warning transitions, and existing dashboard and safety regressions.

Full offline suite:

```sh
python3 -B -m unittest discover -q
```

Three earlier full runs exposed the baseline-known timestamp-sensitive adaptive PV assertion at `test_ha_app.py:231`, differing by exactly `1e-7`; no tolerance was changed. The final full run passed: **331 run, 329 passed, 2 skipped, 0 failed**. The skips are opt-in long-duration stress tests.

No Home Assistant runtime, physical device, broker, GitHub, installation, or live commissioning operation was performed.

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
