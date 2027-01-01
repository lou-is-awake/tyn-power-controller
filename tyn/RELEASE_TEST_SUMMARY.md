# RC2 SOC lease correction

From `tyn/`:

```sh
python3 -B -m unittest test_soc_power_proxy -q
```

Result: **18 passed**. The source-owned SOC lease renews only from currently valid source evidence, while the market/manual hard deadline remains unchanged.

```sh
python3 -B -m unittest test_soc_power_proxy test_independent_safety -q
```

Result: **69 passed, 2 opt-in long-duration stress tests skipped**.

```sh
python3 -B -m unittest test_native_qualification test_price_rollover_wait test_retained_arm_recovery -q
```

Result: **21 passed**.

Routine full discovery reported 282 tests, 2 skipped, and one unrelated exact baseline failure in `test_ha_app.HAAppTests.test_legacy_pv_adaptive_state_reaches_production_forecast_path`; the same seventh-decimal assertion reproduced on the unchanged RC1 tree. No live or production operations were performed. See `RC2_SOC_LEASE_EVIDENCE.md` for scope and limitations.

---

# RC1 integrated release candidate checks

## EV draft concurrency correction

From `tyn/`:

```sh
python3 -B -m unittest test_dashboard_backend_safety test_observe_preview_and_transactions test_dashboard_ingress_security -q
```

Result: **45 tests passed**. The added EV regressions exercise stage/commit/cancel through the HTTP handler for SOC and Duration, two tabs sharing an old stage token, a second tab superseding a draft, missing and stale token HTTP 409 responses, no plan mutation on conflict, and frontend token binding plus staged-field preservation across refresh. The previous 40 focused backend/SOC tests and 9 browser checks were reported for the pre-fix RC1 archive and were not rerun here. No economics replay was run.

## Pre-fix RC1 evidence (exact predecessor)

The parent-reported 40 focused backend/SOC provider tests and 9 real-browser checks belong to the pre-EV-fix RC1 archive. They were not rerun for this narrow patch. No live HA or physical device test was done. The corrected candidate's post-fix affected-route result is the 44-test run above.

Defaults remain observe-only, manually started and disarmed. Retain existing binding configuration on upgrade only after backup; never enable legacy and TYN control concurrently. Verify real mode, export cap, alarms, grid, SOC validity after actual input transitions, and real pricing confirmation before calling commissioning complete.

## Earlier Beta 8 evidence (separate artifact)

# Offline test summary — 1.0.0-beta.8

## Beta 8 targeted backend boundary tests

Focused command from `tyn/`:

```sh
python3 -B -m unittest test_dashboard_backend_safety -q
```

Result: **6 tests passed**. This targeted set covers release success/pending response semantics and cached readback truthfulness; production `sim_step` rejection with no additional Supervisor service writes; `/api/state` settings-field shape after manual dispatch; selected intent separate from execution; and draft-token stale-write rejection.

The final affected-route regression command was:

```sh
python3 -B -m unittest test_dashboard_backend_safety test_observe_preview_and_transactions test_dashboard_ingress_security -q
```

Result: **42 tests passed**. This adds the existing preview/transaction and ingress suites. No economics or historical replay was run for Beta 8. See `BETA8_BACKEND_EVIDENCE.md` for the exact API token requirements.

## Beta 7 historical full-suite evidence (not rerun for Beta 8)

## Focused regression

From `tyn/`:

```sh
python3 -B -m unittest test_soc_power_proxy test_forecast_provider -q
```

Result: **34 tests passed**. Coverage includes the native `Source` → `HostForecast` → `ForecastProvider` → Vo/Va → Fake gateway path across direct SOC, battery-power proxy, return to fresh SOC, proxy expiry, fail-safe action, and qualified recovery. Forecast-provider checks confirm the true SOC timestamp remains visible and stale/invalid leases remain rejected.

## Complete offline suite

```sh
python3 -B -m unittest discover -q
```

Result: **268 tests total, 266 passed, 2 skipped**. The two existing skips are opt-in long-duration heartbeat stress tests. Expected test-only dashboard error logs are redacted by exception class and do not indicate failures.

## Limits

The tests use synthetic native telemetry and an instrumented Fake gateway. The parent supplied live timing evidence; it was not independently queried or changed. No Home Assistant, device, GitHub, production, or live-control operation was performed. Hardware transport/readback and commissioning behavior remain unverified for this correction.
