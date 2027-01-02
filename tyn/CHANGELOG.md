# Changelog

Notable changes are grouped by **New**, **Fixed** and **Removed**, in that order. Empty categories are omitted. The newest version appears first.

## Unreleased

### New

- Reorganised the complete changelog into consistent, user-focused categories.

## Version 1.1.1 — development feedback iteration

### New

- Editable export curtailment price threshold in Settings, in one-cent increments. Applying the setting saves it and updates the active value in Controls without changing ARM intent.
- More detailed operational logs in ARM and observer modes, including volume and value decisions, advisory versus executed outcomes, device readback and heartbeat status.

### Fixed

- Display dashboard times in local time consistently, while preserving schedule and timestamp handling.

### Removed

- Internal settings revision numbers from the review, confirmation and diagnostics screens.
- Redundant Up Next banner from the overview.

## Version 1.1.0 — observer mode, recurring EV forecast and dashboard

### New

- Observer mode: after a verified SAFE release, DISARM continues collecting data and calculating advisory Vo/Va while disabling the executor and heartbeat. Independent authority checks reject unintended execution. The normal Home Assistant App Stop stops TYN.
- Recurring weekly EV load forecasts with individually enabled days, saved settings, quarter-hour starts and duration. One-off bookings take precedence; forecast energy is calibrated and post-EV Q4 recovery is aligned. No charger commands or automatic enablement.
- Separate controller controls and applied readbacks from Settings, with EV and AC planning in their own view. Retain weather-based AC forecasting and current-day overrides.

### Fixed

- Display the full Semantic Versioning number.
- Recover evidenced zero-PV history minutes from existing native observations without writing new chart data. Missing or invalid data remains missing.

**Known limitation:** Authoritative HA Recorder backfill after an app disconnection remains open. See the release verification summary for tests and limitations.

## Version 1.0.8 — input recovery and persistent health warnings

### New

- Independent detection of stalled input streams, with rate-limited repeat warnings and recovery notifications. Existing warning-table schemas remain compatible.
- Daily household load profiles calculated from aligned seven-local-day HA Recorder power means, separating configured native EV and AC consumption. Retain prior complete profiles if coverage is invalid.

### Fixed

- Automatically restore native input subscriptions after transient Home Assistant Core or transport failures, with bounded retries and fresh state reconciliation. Preserve operator intent and safety protections.
- Reconstruct qualified adaptive PV bins from HA Recorder after input recovery. Preserve valid prior data, reject source mismatches and distinguish current model diagnostics from cached forecast history.
- Run both historical reads off the dispatcher and heartbeat paths. Existing Vo/Va rules, ARM and DISARM behaviour remain unchanged.

## Version 1.0.7 — bounded diagnostics and database write reduction

### New

- Retain 72 hours of timestamped heartbeat diagnostics within the running process without adding a persistent recorder.
- Document how valid held load and AC readings contribute to historical learning without qualifying as fresh dispatch inputs.

### Fixed

- Initialise the climate table at startup and prune two-day history hourly rather than on every wake, retrying after a rollback.

### Removed

- Redundant SQLite writes for unchanged state, price intervals, same-timestamp observations, inactive warnings and identical journal entries. Preserve new samples, changed values, timestamps, history and safety transitions.

## Version 1.0.6 — actuator precision, dashboard fixes and documentation

### New

- Consolidated setup and operating documentation, including paired native EV meters, SOC liveness, local-time/DST behaviour and version-specific limits.

### Fixed

- Use consistent two-decimal actuator setpoints for authorisation, writes and readback. Positive numerical readbacks within ±0.01 native units match; SAFE zero, mode, physical limits and authority checks remain exact or unchanged as applicable. No Vo/Va changes.
- Preserve partial measured chart streams and mark incomplete bins rather than substituting zero.
- Clarify chart legends and power, price and SOC units; display forecast SOC shading only after NOW, retain reserve glide context, and show confirmed prices on the main view and raw Va reasoning in Diagnostics.

### Removed

- Superseded development and historical evidence from the source package.

## Version 1.0.5 — Q4 recovery qualification and preserved ARM release fix

### Fixed

- Calculate Q4 after retaining the energy required to serve planned next-cycle demand without avoidable grid import and recover to the sell cutoff plus five percentage points following committed EV charging.
- Distinguish unavailable Q4 from confirmed zero when forecast coverage is incomplete. Preserve the Q4 deadline and Va price and physical guards.
- Anchor SOC shading at measured NOW and show forecast shading only after it.

### Removed

- Q4-only near-dusk restriction. Q1–Q3, previous Q2 stage behaviour and 1.0.4 ARM, DISARM and warning safeguards remain unchanged.

## Version 1.0.4 — operator ARM and release correction

### Fixed

- Separate operator ARM intent from temporary executor authority so manual profiles remain available in SAFE and during incomplete price intervals, subject to physical guards, serial writes and readback.
- Keep manual profiles through Amber rollover or missing price pairs until their timer expires or a genuine physical protection requires SAFE.
- Persist verified DISARM release, retry an unverified final SAFE, and prevent heartbeat, wake or restart reconciliation writes after release.
- Debounce transient verified SAFE changes in health warnings.

## Version 1.0.3 — held SOC liveness

### Fixed

- Allow a configured native gateway communication metric to qualify valid held SOC while retaining direct SOC and the existing 120-second lease. Installations without that optional binding retain the battery-power proxy. No new polling or control logic.

## Version 1.0.2 — persisted-settings compatibility hotfix

### Fixed

- Load saved Version 1.0.0 settings by ignoring only the two retired EV detector keys. Preserve settings revision, calibration, policy, all other settings and history.

## Version 1.0.1 — EV meter and health warning maintenance release

### New

- Optional native EV power and cumulative energy meter bindings, with unit normalisation, valid zero and unchanged readings, and unavailable/reset-gap handling.
- Deduplicated health warnings and recovery notifications using the configured notification target. No additional control gate, HA entity or recorder retention; the stopped-app monitor remains separate.
- Optional legacy notify-service target for installations using a mobile-app notification service rather than an entity. The default v1.0.0 notification path remains available.

### Fixed

- Decompose measured total load once and avoid double counting overlapping live EV demand and committed plans by using their maximum contribution. Preserve existing settings, plan state and forecast behaviour.

### Removed

- Duplicate load-minus-AC EV detection and internal EV energy integration, replaced by optional native meters.

Baseline: public GitHub commit `76766d7ef9b80f45bd2fa534fecc41ce6e0fc9a0`. Offline test outcomes are recorded in `RELEASE_TEST_SUMMARY.md`.

## Version 1.0.0 — prepared for acceptance

### New

- Initial public source package under GPL-3.0-only, with provenance, setup, operation and adaptation guides.

### Fixed

- EV live lease integration, alongside preceding dashboard and guarded restart updates. No economic or actuator changes.

Verification: 96 focused regression tests passed.
