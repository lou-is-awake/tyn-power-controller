# Sanitized predecessor parity audit — TYN 0.9.29

This repository document uses logical roles and counts only. Exact predecessor identifiers are held in a separate private owner inventory and are intentionally excluded from the package. The audit describes offline source/tests; it does not authorize removal of legacy HA state.

## Scope and result

| Family | Count | TYN replacement path | Current offline evidence | Cutover limit |
|---|---:|---|---|---|
| AC forecast automations | 8 | `forecaster.Forecast`, `runtime.Runtime.ac`, persisted preferences | Schedule, cutoff, local weather and manual forecast preference tests | TYN forecasts AC demand; it does not switch physical AC. Same-day preference import now follows the legacy Sydney 09:00 assessment day. |
| EMS / HAEO policy and safety automations | 15 | engine, executor, independent heartbeat, runtime and dashboard | Native qualification, price rollover and independent-safety suites; long stress cases are separately recorded | Physical SAFE/readback, actual sole owner, equipment expiry and grid-loss response require commissioning. |
| Load-profile automations | 2 | native Recorder aggregation, `Local` and load forecaster | Once-daily profile, complete-history, rollback and preservation tests | Live Recorder equivalence for irregular histories remains unverified. |
| EV plan/session automations | 5 | EV plan/session state, notifier and optional power publication | Session detection/closure, plan expiry, dedup, restart and fake notification tests | Actual EV meter calibration, HA Energy statistic continuity and real notification service remain unverified. |
| PV learner automations | 2 | native PV source, app-owned raw/shaded learner and forecast | Qualifying/decay/midnight and timestamp-aligned raw/effective chart tests | Actual live learner qualification and retained-message cleanup remain commissioning checks. |
| Legacy scripts | 15 | Settings transaction; internal load/PV/EV functions; validated executor; internal dashboard state | Function-level tests are enumerated in `FUNCTIONAL_PARITY_MATRIX.md` | Legacy consumers must be checked before old producers or helpers are retired. |
| Candidate helper state | 101 | App-owned preference, learned state, policy and runtime state | Fresh start, validated optional migration, restart/idempotence and authority exclusion tests | Exact values are only imported when a complete explicit map is supplied; no current live values were imported. |
| Custom MQTT outputs | 6 | Internal app state for forecast/guard roles; optional separate EV power discovery | Fake-provider/allowlist, expiry and restart tests | TYN does not duplicate old topics. Retain old producers until all legacy consumers are retired. |
| Legacy dashboard views | 14 | One responsive TYN ingress dashboard with grouped task sections | Synthetic desktop/mobile rendering and view mapping | Legacy custom card pixel equivalence and live ingress rendering are not established. |
| Retained items outside replacement scope | 3 garage routines, 1 grid alert, 2 person entities and upstream integrations | Remain owner-managed, unchanged | Scope exclusion documented | Keep these during migration unless separately changed by the owner. |

## Configuration and user functions

The package exposes app options for `app_mode`, ownership-handover assertion, native/control/optional migration maps, optional dated profile seed, EV power reporting, legacy notification retirement, and a notification service allowlist. Dashboard preferences include spike and negative-import thresholds, normal sell cutoff, reserve/glide blocks, AC cutoff and schedule, EV charger current/calibration/energy-per-SOC, and PV shading/adaptive controls. EV plan/session actions and AC forecast controls do not operate physical appliances. Manual dispatch and arming are capability-gated and absent in default observe-only mode.

## Safety, migration and removal

- Fresh start is observe-only, disarmed, with no legacy helper requirement and no command gateway.
- Optional one-time migration imports validated settings/learning/preferences only. No inverter arm, forced mode, timer, pending intent, cached price or legacy command authority is restored.
- The 09:00 Sydney AC assessment window begins at 09:00 and ends at the next 09:00. An override changed before 09:00 belongs to the prior assessment window and expires at that reset; one changed after 09:00 remains valid through midnight and until the next 09:00.
- Passive observe-only uninstall has no TYN-created HA helpers/scripts/automations/dashboard registrations to remove.
- When optional MQTT EV reporting has been commissioned, withdraw only TYN-owned retained discovery configuration, verify no ghost discovery after broker reconnect, preserve the user's pre-existing EV Energy Integration entity/history, then uninstall. This commissioned cleanup sequence is not yet verified end to end.
- During control cutover, retain legacy producers until their consumers have been retired; TYN creates no duplicate publications. Confirm one device writer and verified SAFE/readback before legacy control is removed.

## Offline evidence and remaining gates

The current routine suite is 240 passed with two opt-in long tests skipped; both long independent-heartbeat tests passed in a separate 0.9.27 run. The 0.9.29 delta changes only AC preference assessment-day reset and latch-preservation handling plus tests/docs; heartbeat scheduler and dispatch logic are unchanged. Real Supervisor lifecycle, physical device response, MQTT retained cleanup, EV Energy recorder continuity, live notifications, native source freshness behavior and actual cutover remain unverified.
