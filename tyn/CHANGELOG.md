# Changelog

## Version 1.05 — Q4 recovery qualification and preserved ARM release fix

- Compute Q4 from Q2 less the minimum extra retained inventory needed to serve planned next-cycle load without avoidable grid import and recover to the sell cutoff plus five points after committed EV charging.
- Keep Q4 unavailable distinct from resolved zero when forecast coverage cannot establish the result; preserve the existing Q4 deadline and Va price/physical guards.
- Preserve 1.04 manual ARM through price rollover, durable DISARM writer release, and transient health-warning debounce. Remove Q4-only near-dusk gate while retaining Q1–Q3 and prior Q2 stage behavior.
- Anchor SOC fill at measured NOW and forecast only to the right; keep history and recorder unchanged.

## Version 1.04 — operator ARM and release correction

- Separate operator ARM intent from temporary executor authority so manual profiles remain available in SAFE and through incomplete price intervals, while enforcing physical guards, serial device writes and readback.
- Keep manual profiles through Amber rollover or missing pairs until the existing timer expires or a genuine physical protection requires SAFE.
- Persist verified operator DISARM release; retry an unverified final SAFE and stop heartbeat, wake and restart reconciliation writes after release.
- Debounce transient verified SAFE transitions in health warnings.

## Version 1.03 — held SOC liveness

- Use an explicitly configured native gateway communication metric as alternative evidence for a valid held SOC; retain direct SOC and the existing 120-second lease. No new polling or control logic. Existing installs without the optional binding retain the battery-power proxy.

## Version 1.02 — persisted-settings compatibility hotfix

- Ignore only the two retired EV detector keys when loading saved Version 1.00 forecast settings. Preserve revision, calibration, policy, and all other settings and history.
- No changes to control, VoVa, forecast logic or meter handling. Supervisor machine version 1.0.2.

## Version 1.01 — EV meter and health warning maintenance release

- Replace duplicate load-minus-AC EV detection and internal EV energy integration with optional native EV power and cumulative energy bindings. Normalize W/kW and Wh/kWh, preserve valid zero/unchanged reports, expose unavailable/reset gaps, and retain EV planning and forecast behavior.
- Decompose measured total load once; live EV and committed plan overlap by maximum contribution. Existing installations keep their settings and plan state; EV meter bindings remain optional.
- Add deduplicated actionable health warning and recovery transitions from existing state, reusing configured notifications. No added control gate, HA entity, or long-term recorder retention. The external stopped-app monitor remains separate.
- Preserve the v1.00 notification entity path by default, and add an explicit legacy notify-service target for installations where `notify.mobile_app_*` is a service rather than an entity. Both paths are constrained to one configured `notify` target.
- Baseline: public GitHub commit `76766d7ef9b80f45bd2fa534fecc41ce6e0fc9a0`. Offline test outcomes are recorded in `RELEASE_TEST_SUMMARY.md`.


## Version 1.00 — prepared for acceptance

- Exact effective EV live lease integration; 96 focused regressions passed.
- Retain preceding dashboard and guarded restart updates; no economic or actuator changes.
- GPL-3.0-only, provenance, setup, operation and adaptation guides.


## 1.0.0-rc.6 — preserve EV and authority intervals

- Keep the source/price grid intact: EV observation and active-lease timestamps no longer create provider or engine rows, including when there is no EV session.
- Integrate planned and observed EV power-time overlap as a weighted mean inside each existing row. Exact EV start/end/expiry is conserved without fractional engine minutes; a five-minute current confirmed Amber slot remains one current slot. Future 15-minute committed boundaries aligned to the five-minute engine grid remain integral rows.
- Preserve maximum-of-plan-and-observation overlap; do not add planned and detected EV power. A plan cannot project beyond its end without genuinely fresh post-end active evidence. Unplanned detected active sessions remain supported.
- Persist an atomic fail-closed disarm marker beside the app database before attempting SQLite DISARM. On restart the marker overrides an older ARM; a fresh explicit ARM clears it only after its own durable write succeeds. SAFE still runs when persistence fails. If both SQLite and the app data directory are unwritable, persistence fault is explicit and the current process remains disarmed; durable evidence across total storage failure is not possible.
- Replace ambiguous empty AC schedule text with “No AC forecast periods scheduled”; missing/blocked forecast data remains explicitly unavailable.
- Focused tests: 94 passed. Chromium loopback dashboard checks: desktop, portrait, landscape; 6 state GETs, zero action POSTs, no browser errors. No live or production operations.

## 1.0.0-rc.5 — dashboard, EV interval, and restart-intent corrections

- Remove chart hover tooltips and pointer crosshairs. Add fixed Sydney-local date/time ticks and a Now marker over the rolling −6/+24-hour display.
- Shade SOC on its independent percent scale; retain the fixed ±14 kW power axis and reserve schedule.
- Draw known one-minute grid-meter zero intervals as coloured horizontal strokes, signed nonzero intervals as bars, and missing intervals as gaps. Use exact bucket boundaries rather than carrying samples across gaps.
- Show signed meter precision to 0.001 kW in the grid tile, separate from current grid-connection state.
- Retain the most recently completed valid Vo physical projection in a dashboard-only cache across ordinary slot refreshes, with source time and age. It is never fed to the executor.
- Preserve Q1–Q4 disclosure state during refresh; preserve active form drafts and focus; improve disabled-control explanations and manual labels.
- Show the current Va action/quantity separately. No future signed-grid schedule is inferred where Va does not publish one.
- Persist operator arm/disarm preference only. Restored ARM is not authorization and still requires startup SAFE-first reconciliation and fresh executor checks; first install or missing/corrupt preference defaults disarmed. No prior command or override state is restored.
- Clip EV plan contribution at exact start/end/expiry boundaries. Split provider intervals at those boundaries so energy is conserved. Continue beyond plan end only with fresh active-session evidence; no-plan active detection remains available.
- Sanitize a synthetic ingress test hostname to the reserved `.invalid` domain.
- Focused suite: 76 tests passed. Playwright Chromium loopback browser check passed at desktop 1440×1000, portrait 390×844, and landscape 844×390, including five-second refresh persistence and zero action POSTs. No full suite, live HA, hardware, GitHub, or historical replay was run.

## 1.0.0-rc.4 — version-only package

- Repackage the accepted RC3 candidate under version 1.0.0-rc.4. RC4 source SHA-256: `cfc9a08ce7d2054c0c57ff0f4f2121884df2dac16da57aa2c6e9f671aec787f0`.
- RC4 inherited RC3 evidence; the RC5 changes above are based on its exact archive.

## 1.0.0-rc.3 — dashboard status and energy/market charts

- Project current Va status from the completed resolver record and same-slot confirmed pair. Neutral self-consumption is an evaluated outcome; a device's self-consumption profile alone is never treated as a Va decision.
- Keep a current slot with no completed Va result visibly pending. Show completed prior decisions as previous, with their recorded evaluation time when available; do not copy an unresolved slot's timestamp onto an older result.
- Read the controller decision and Va timing together under the existing controller lock, and keep the executor profile/readback panel separate from Va status.
- Replace the combined plot with synchronized signed power-balance and market/grid-flow charts. Use a fixed ±14 kW axis, separate SOC/reserve percent axis and market-price axis, interval widths derived directly from timestamps, and gaps for missing observations. True zero remains visible; negative buy/FiT values do not change import/export sign.
- Add optional read-only `grid_power` chart binding (W, positive import / negative export). It is not a Vo/Va or executor input.
- Keep observe-only behavior and all decision, economics, forecast, heartbeat and executor policies unchanged.
- Completed neutral self-consumption comparisons show Hedge and Wait alternative as Not applicable; blocked or unresolved results retain their distinct unavailable labels.
- Coalesce optional chart-only signed grid telemetry into time-weighted one-minute means in the normal observation transaction; omit incomplete buckets and prune history daily instead of per event.
- Full offline suite: 296 run, 294 passed, 2 existing opt-in long-duration tests skipped. Final focused dashboard/status/native-grid checks: 41 passed. Local browser render checks cover desktop, mobile portrait and mobile landscape with synthetic fixtures.

## 1.0.0-rc.2 — renewable SOC qualification lease

- Refreshed RC2: apply the reserve schedule at each future physical slot while retaining the current measured reserve as the hard floor for the current slot. The future schedule continues to follow the validated 2–40% settings range.
- Report Q1 as the total firm bridge need through its last shortage interval, with the first deficit and cumulative incremental obligations shown separately. Va evaluates the causal price and replacement window through the last obligation instead of treating the total as due at the first deficit.
- Preserve the RC2 heartbeat lease behavior and all current-action reserve, cutoff, price, authority, and readback guards.
- Separate the immutable confirmed-market/manual authority deadline from the source-owned SOC qualification lease.
- At an independent heartbeat check, revalidate current SOC qualification before acting on the previous lease expiry. Fresh same-plant battery-power evidence can renew only that SOC lease for the same generation and verified target.
- Keep the confirmed Amber interval, 420-second confirmation-age cap, finite manual expiry, physical SOC protection, readback checks, and 30-second runtime-progress timeout unchanged.
- Add deterministic native-composition regressions for lease renewal across 120 seconds, proxy loss, price rollover, manual expiry, and protective SOC floor.
- No Vo/Va economic change, target change, live HA operation, deployment, or historical replay.

## 1.0.0-rc.1 — integrated dashboard and backend

- Merge frozen dashboard refresh and mobile layout, settings draft-token contract, truthful release feedback.
- Bind EV stage, commit, and cancel requests to the corresponding server-issued stage generation; commit uses the exact one-use token returned by that tab's successful stage response.
- Reject stale or missing EV tokens with HTTP 409 before plan mutation; the browser does not retry a conflicted EV action and clears its stale staged token.
- Retain Beta 8 source/physical safeguards and Beta 7 SOC lease fix; no economics changes.
- Focused offline EV two-tab/API regression passed; live commissioning pending.

## 1.0.0-beta.8 — backend action/readback truthfulness

- Keep the frozen dashboard frontend and Vo/Va economics unchanged.
- Restrict `sim_step` to the isolated Fake gateway and reject direct production HA requests before simulation can run.
- Report release completion only after fresh SAFE readback; an unverified release is `safe_pending`, never a successful disarm claim.
- Keep settings form fields distinct from readback fields, and expose selected intent/Q quantities separately from executor profile/readback.
- Add opaque rotating draft tokens with explicit HTTP 409 stale-draft handling; see `BETA8_BACKEND_EVIDENCE.md` for exact request bodies the frozen frontend must send.

## 1.0.0-beta.7 — SOC proxy lease through forecast provider

- Preserve the HA SOC measurement timestamp and pass its existing source-owned validity deadline separately into the pure forecast provider.
- The provider now honors that deadline: the ordinary 120-second SOC window remains unchanged, and the existing same-plant battery-power proxy can qualify an unchanged SOC only while its own 120-second lease is live.
- Added full native-composition regressions for repeated fresh battery-power reports across the direct-to-proxy boundary, return to a fresh SOC report, stale-proxy SAFE fallback, and guarded recovery.
- No Vo/Va economics, normal dispatch profile, Amber policy, command limits, heartbeat policy, input thresholds, or dashboard HTML changes.

## 1.0.0-beta.6 — backend state and operations visibility

- Preserve Beta 5 HTML/CSS/JS byte-for-byte. This candidate changes only the backend dashboard snapshot adapter, bounded runtime logs, and their tests.
- Map current `engine.Decision` records into the API's Q1–Q4 and Va fields, and report whether the last decision matches the current confirmed market interval. Preserve compatibility with the older compact decision-record shape.
- Expose the active executor stage and cached readback separately. Observe-only state explicitly reports that it has no actuator path or device readback. The state endpoint performs no device reads or writes.
- Add deduplicated INFO summaries per confirmed Amber pair and state-change logs for authority, SAFE/recovery, transaction-stage exceptions, and execution outcomes. Logs use UTC and omit entity IDs and raw telemetry payloads.
- No change to Vo/Va economics, forecast logic, executor decisions, safety policy, or HTML rendering.


## 1.0.0-beta.5

- Reorganized the dashboard into Observed Now, recommendation, Up Next, measured tiles, one integrated energy-and-price chart, Q1–Q4 explanation, EV & AC, Controls, and Diagnostics.
- Added a bounded nine-day store of coherent confirmed Amber intervals from the already-ingested native cache. The chart displays actual pre-NOW price steps and covered forecast steps on elapsed timestamps; it leaves gaps unfilled. Price values and endpoints are available to pointer and keyboard users. All plotted traces are clipped to the exact −6 h/+24 h area. Price segments expose interval, value, measured/forecast status, and endpoints through hover and keyboard focus.
- Kept the latest market inputs separate from the cached price-independent Vo physical result. When Amber confirms a current pair, Va receives refreshed future price estimates on the existing physical grid without rerunning the physical forecast or extending price coverage.
- Marked Vo ESS/SOC traces as physical baseline projections, separated from Va recommendations and device command state. Observe-only UI explicitly states that no device readback or command is available.
- Failed refreshes visibly mark the snapshot stale and suppress previous recommendations and current prices until refresh recovers. Mobile measured tiles use the requested two-by-two layout; the chart uses a dedicated responsive viewBox so mobile axes remain legible. Visible timestamps are concise Sydney-local times and actions use plain labels, with raw freshness detail moved to Diagnostics.
- Kept control identity and policy unchanged; no economic ranking or forecast model changes.

## 1.0.0-beta.4 — dashboard and input-display parity

- Keep the same-plant battery-power proxy and restore its 120-second fallback consistently. Routine valid proxy renewals do not wake the heartbeat or planner; proxy loss/restoration still requests the required immediate safety/re-evaluation path.
- Display EV plan method as SOC or Duration, local quarter-hour start choices over the next 24 hours, and half-hour duration steps from 0.5 to 24 hours.
- Show SOC controls as whole percentages. Convert values only at the settings boundary; a persisted `0.2` sell cutoff still displays 20%, while entering 2 stages 2%.
- Group backup reserve blocks with Backup SOC Glide, EV calibration under EV, and AC settings under AC. Display the 450-minute hard cutoff as 07:30 Sydney local.
- Add Q1–Q4 labels and tap-open definitions.
- Present a 30-hour rolling chart with six hours of app-owned history and 24 hours of forecast on actual timestamps, fixed ±14 kW power scale, a zero line and NOW marker, price scale, and SOC shade overlay. Missing series remain unavailable; future ESS/SOC values require a current cached Vo plan. Battery-power sign inversion is display-only.
- Format small absolute AUD/kWh values as cents and values at or above one dollar in dollars, preserving negative prices and suppressing negative zero. Separate timestamped stages and elapsed durations in the timing panel.
- Reject cached Vo traces from a previous five-minute slot in the dashboard.

## 1.0.0-beta.3 — same-plant SOC liveness proxy

- Optional `battery_power` input may qualify an otherwise valid unchanged SOC state after its HA timestamp passes the direct 120-second freshness period. The SOC value and timestamp are not rewritten; status identifies direct versus proxy qualification.
- No Vo/Va, price, physical, executor, heartbeat, or actuator policy change. No MQTT subscription or upstream setting change.

Earlier development history is retained in the source provenance and parity records; this changelog summarizes the two beta candidates in this package lineage.

Final assembled Version 1.00: 96 targeted tests plus one Docker COPY/import and fake-startup packaging test passed (97 total).

Final revision: validated settings Apply works while armed, including normal owned journal state. The API preserves authority and does not write actuators directly; the next normal runtime pass re-evaluates. Stale tokens, pending SAFE recovery and offline state remain blocked. 108 focused/dashboard/packaging tests passed, plus an independent JavaScript gate check. A new full browser rendering test could not run because Chromium is unavailable in the review environment. Earlier RC6 screenshots are historical synthetic evidence, not this updated UI.
