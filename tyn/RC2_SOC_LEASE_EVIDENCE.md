# 1.0.0-rc.2 — SOC lease correction evidence

## Change

The deployed RC1 trace supplied for this task showed a verified normal target released roughly every 120 seconds even while same-plant battery-power reports continued to qualify the unchanged SOC. RC1 combined the provider-owned SOC lease with the confirmed-market/manual authority expiry. RC2 stores those deadlines separately. Heartbeat validates the current source-owned lease before acting on its earlier cached expiry, and can renew that lease only while the same target and authorization generation still match. The current confirmed Amber interval, its confirmation-age bound, any finite manual expiry, verified device profile, protective SOC floor, and runtime-progress timeout remain hard conditions.

The heartbeat does not invoke Vo/Va, replan, change the intent, advance the generation, issue a device write, or extend the market/manual deadline during a valid lease refresh.

## Focused regression results

Commands run from `tyn/`:

```sh
python3 -B -m unittest test_soc_power_proxy -q
```

Result: **18 tests passed**. Added cases prove:

- unchanged SOC remains authorized across the 120-second direct-SOC boundary when a fresh same-plant battery-power report renews its lease; same command ID, generation, target, hard deadline, and fake-device write log are preserved;
- an expired battery-power proxy still requests and verifies SAFE;
- an estimated new Amber pair at the five-minute boundary cannot extend the old command;
- finite manual expiry remains an immutable hard limit; and
- fresh SOC below the existing protective boundary forces SAFE.

```sh
python3 -B -m unittest test_soc_power_proxy test_independent_safety -q
```

Result: **69 tests passed, 2 opt-in long-duration stress tests skipped**. This includes the added cases plus the existing A01–A16/HB-related runtime safety coverage in those modules.

```sh
python3 -B -m unittest test_native_qualification test_price_rollover_wait test_retained_arm_recovery -q
```

Result: **21 tests passed**.

A routine full discovery run reported 282 tests, with 2 opt-in skips and one failure in `test_ha_app.HAAppTests.test_legacy_pv_adaptive_state_reaches_production_forecast_path`. The same exact one-unit-in-the-seventh-decimal assertion failure was reproduced against the unchanged RC1 baseline, so it is not caused by RC2 and was left untouched. No historical economic replay was run.

## Limits

These tests use synthetic native inputs and an instrumented fake gateway. They verify the candidate implementation, not a fresh live Home Assistant/plant run. No live HA, device, repository, GitHub, or production action was performed. The owner-supplied live trace motivated this fix; this agent did not independently query it. Physical transport, actual readback, and deployment commissioning remain unverified here.
