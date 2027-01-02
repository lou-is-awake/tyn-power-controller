# Changelog

## Version 1.1.1 — development feedback iteration

- Expose the ordinary-export curtailment threshold (AUD/kWh, $0.01 increments) in Settings; persist on Apply and show the active value in Controls. Requalify prior automatic authority safely without changing operator ARM intent.
- Hide internal setting revision numbers from the user-facing review, confirmation and diagnostics; retain optimistic concurrency.
- Present all dashboard timestamps in local time without timezone labels and remove the redundant Up Next overview banner. Preserve underlying schedule and timestamp offsets.
- Expand operational logging in observer and ARM modes, distinguishing same-slot advisory and executor outcomes and reporting meaningful Vo/Va evidence, cached readback, heartbeat outcome and parked DISARM status. Keep diagnostic output bounded and off the controller's I/O path.
- Development acceptance remains pending; do not treat an offline source candidate as a stable public release.

## Version 1.1.0 — observer mode, recurring EV forecast and dashboard

- After verified final SAFE release, DISARM keeps the app observing, collecting data and calculating advisory Vo/Va, while stopping actuator executor and independent heartbeat activity. Independent authority rejection protects against an accidentally invoked entry point. Normal HA App Stop stops the process.
- Add persisted, separately enabled weekly EV forecast rows with disabled defaults, quarter-hour Sydney-local starts, duration, one-off precedence, calibrated power, DST diagnostics and aligned post-EV Q4 recovery. No charger commands.
- Separate main controller/manual dispatch and applied readbacks from Settings configuration; keep EV/AC planning in its own view, preserve weather-based AC and current-day manual override. Correct the displayed version to full Semantic Versioning.
- Reconstruct a fully evidenced held PV zero minute from existing native observations without new chart writes; missing/invalid coverage stays missing. Authoritative HA Recorder backfill after app disconnect remains open.
- See the release verification summary for actual tests and outstanding limitations. No new hardware compatibility, required entity binding or live commissioning claim.


## Version 1.0.8 — input recovery and persistent health warnings

- Restore native input subscriptions automatically after transient Core/transport failures, with bounded retries and fresh state reconciliation. Preserve durable operator intent and existing SAFE/authority protections.
- Report a confirmed stalled input stream independently of the native event loop; repeat unresolved health warnings at a rate-limited interval and report recovery. Keep older warning table schema compatible.
- Reconstruct qualified adaptive PV bins from original HA Recorder evidence following input recovery; preserve valid prior state, reject genuine source mismatches and show current model diagnostics separately from cached forecast history.
- Compute the daily seven-local-day load profile from aligned HA Recorder power means for total load, AC and configured native EV. Retain prior dated complete profiles when coverage is invalid. Both historical reads run off the dispatcher/heartbeat path.
- Keep current Vo/Va decision rules, manual ARM, full DISARM release and existing retained diagnostics unchanged.

## Version 1.0.7 — bounded diagnostics and database write reduction

- Retain process-local, timestamped heartbeat diagnostic history for 72 hours; no additional persistent recorder. Preserve heartbeat cadence, checks and SAFE behavior.
- Document why valid, held load and AC values still contribute to historical profile learning after live freshness expires, without qualifying as fresh input for current adjustments or dispatch.
- Reduce redundant SQLite writes for unchanged local state, observed price intervals, same-timestamp observations, inactive warnings and identical journal state. Preserve new samples, changed values, source timestamps, history, safety transitions and commit boundaries.
- Create the climate table at startup and prune its two-day history hourly instead of on every wake; retry pruning after rollback.

## Version 1.0.6 — actuator precision, dashboard fixes and documentation

- Canonicalize numeric actuator setpoints to two decimal places before writes and use the same canonical target for authorization and readback. Positive numeric readbacks within inclusive ±0.01 native units match; SAFE zero and mode remain exact, and physical limits and authority checks remain in force. No Vo/Va calculation changes.
- Consolidate current documentation and remove superseded development and historical evidence from the source package. Clarify current setup, paired native EV meter requirements, SOC liveness, Sydney/DST behavior, and version-specific operating limits.
- In the dashboard, preserve partial measured streams and mark incomplete bins rather than filling missing streams with zero; use human-readable chart legends and explicit power/price/SOC units; shade forecast SOC only to the right of NOW; keep the reserve glide as schedule context; and show current confirmed prices on the main view with raw Va rationale and comparisons in Diagnostics.

## Version 1.0.5 — Q4 recovery qualification and preserved ARM release fix

- Compute Q4 from Q2 less the minimum extra retained inventory needed to serve planned next-cycle load without avoidable grid import and recover to the sell cutoff plus five points after committed EV charging.
- Keep Q4 unavailable distinct from resolved zero when forecast coverage cannot establish the result; preserve the existing Q4 deadline and Va price/physical guards.
- Preserve 1.0.4 manual ARM through price rollover, durable DISARM writer release, and transient health-warning debounce. Remove Q4-only near-dusk gate while retaining Q1–Q3 and prior Q2 stage behavior.
- Anchor SOC fill at measured NOW and forecast only to the right; keep history and recorder unchanged.

## Version 1.0.4 — operator ARM and release correction

- Separate operator ARM intent from temporary executor authority so manual profiles remain available in SAFE and through incomplete price intervals, while enforcing physical guards, serial device writes and readback.
- Keep manual profiles through Amber rollover or missing pairs until the existing timer expires or a genuine physical protection requires SAFE.
- Persist verified operator DISARM release; retry an unverified final SAFE and stop heartbeat, wake and restart reconciliation writes after release.
- Debounce transient verified SAFE transitions in health warnings.

## Version 1.0.3 — held SOC liveness

- Use an explicitly configured native gateway communication metric as alternative evidence for a valid held SOC; retain direct SOC and the existing 120-second lease. No new polling or control logic. Existing installs without the optional binding retain the battery-power proxy.

## Version 1.0.2 — persisted-settings compatibility hotfix

- Ignore only the two retired EV detector keys when loading saved Version 1.0.0 forecast settings. Preserve revision, calibration, policy, and all other settings and history.
- No changes to control, VoVa, forecast logic or meter handling. Supervisor machine version 1.0.2.

## Version 1.0.1 — EV meter and health warning maintenance release

- Replace duplicate load-minus-AC EV detection and internal EV energy integration with optional native EV power and cumulative energy bindings. Normalize W/kW and Wh/kWh, preserve valid zero/unchanged reports, expose unavailable/reset gaps, and retain EV planning and forecast behavior.
- Decompose measured total load once; live EV and committed plan overlap by maximum contribution. Existing installations keep their settings and plan state; EV meter bindings remain optional.
- Add deduplicated actionable health warning and recovery transitions from existing state, reusing configured notifications. No added control gate, HA entity, or long-term recorder retention. The external stopped-app monitor remains separate.
- Preserve the v1.0.0 notification entity path by default, and add an explicit legacy notify-service target for installations where `notify.mobile_app_*` is a service rather than an entity. Both paths are constrained to one configured `notify` target.
- Baseline: public GitHub commit `76766d7ef9b80f45bd2fa534fecc41ce6e0fc9a0`. Offline test outcomes are recorded in `RELEASE_TEST_SUMMARY.md`.


## Version 1.0.0 — prepared for acceptance

- Exact effective EV live lease integration; 96 focused regressions passed.
- Retain preceding dashboard and guarded restart updates; no economic or actuator changes.
- GPL-3.0-only, provenance, setup, operation and adaptation guides.

