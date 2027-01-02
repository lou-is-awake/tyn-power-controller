# Operation and troubleshooting — Version 1.1.2

## Read the dashboard

Vo is the physical volume view: the forecasted energy and plant constraints that make charging or discharging physically available. Va is the value view: how confirmed import and feed-in prices affect selection. A Vo opportunity can exist without Va selecting it. An unselected opportunity is not necessarily an error; inspect the price pair, reserve, SOC, forecast coverage, safety gates, and current inputs.

The first operating priority is to avoid avoidable grid imports. After forecast
household demand and the reserve glide are covered, Va can maximize the value
of excess captured PV using the existing price, efficiency, wear and margin
rules. It does not buy energy into the battery merely to replace a sale.

## Q1–Q4 quantities

These quantities are described by the internal keys Q1–Q4:

- **Grid needed (Q1):** forecast grid energy needed to meet demand before the
  next solar return after available battery inventory is accounted for.
- **Battery above needs (Q2):** stored battery energy above forecast household
  demand and reserve through the next solar return. Q2 is a candidate volume,
  not an unconditional instruction to sell.
- **Excess solar (Q3):** forecast solar energy that neither household load nor
  battery charging can absorb.
- **Battery available to sell (Q4):** the physically qualified subset of Q2.
  Q4 can never exceed Q2. The remaining Q2−Q4 is conditional and can be sold
  only when a covered chronological forecast establishes an actual later
  grid-to-load replacement obligation and confirmed prices support that trade.

Q4 uses timestamped total load and the existing P50 PV forecast as provided;
it adds no solar uncertainty derating. Planned EV load is simulated in full,
with PV serving concurrent load first and the battery supplying any remainder.
For an effective one-off or recurring EV plan overlapping the next PV period, the sell-cutoff-plus-five-percentage-points recovery target is checked after the last applicable EV interval ends. Without a planned EV, recovery must reach
that target during the covered next PV cycle. The scheduled reserve glide is
the discharge floor through the simulation; cutoff plus five is not a new
floor during the EV. Existing SOC, sell cutoff, export, converter and device
limits still apply. Overnight AC and other already projected loads remain in
the timestamped forecast. Actual site load already includes EV; learning
decomposes it once, and a live meter plus an overlapping plan is not double
counted.

A displayed **zero** means the covered physical forecast resolved Q4 and no
Q2 volume qualifies. **Unavailable** means the forecast coverage cannot
establish Q4. Unresolved Q4 ordinarily uses the bounded pure stored-Q2 fallback, except when a recurring EV obligation could not be resolved; that unknown load does not qualify a fallback stored-energy sale.
Resolved-zero Q4 instead leaves Q2 conditional on credible replacement cost.
If conditional price coverage is missing, Va waits for a later confirmed
cycle. None of these states invalidates the other Vo quantities.

### Automated battery sales

The Vo/Va SELL decision describes power allocated to net grid export, not the whole-battery output. The executor uses the independent grid-point export cap to limit the planned sale and retains the configured ESS discharge and PCS ceilings so local demand can be supplied. RATION_ESS retains its deliberate zero-discharge behavior. In commissioning, check actual grid, battery and household power during a small sale, including a changing load and when total output approaches the PCS ceiling; device mode and limit readback do not by themselves prove physical load priority.

The dashboard names the four questions **Grid needed**, **Battery above needs**, **Excess solar**, and **Battery available to sell**. Q4 describes the chronological next-cycle load and planned-EV obligation plus recovery to the sell cutoff +5 percentage points; resolved zero and unavailable remain different states. The two explanatory charts label measured and forecast flow distinctly. The signed power-balance chart uses kW for supply/use and percent for SOC; the market/grid-flow chart uses kW and ¢/kWh. Missing measured streams stay missing and partial bins are marked. A held PV zero can be reconstructed from existing native observation rows when all four quarter-minute buckets have valid zero evidence and no invalid or nonzero observation appears within the minute. This is a read-only chart operation, without repetitive writes or a fresh-dispatch claim. Missing quarters, unavailable readings or transport gaps stay missing. Historical dashboard gaps during an app-only disconnection are not yet reconstructed from HA Recorder. The optional grid display retains its existing freshness/coverage boundary; current age is reported separately. Measured SOC history is preserved, and forecast SOC shading begins at the measured value at NOW and extends only to the right. The scheduled reserve glide is shown as dashed context and no current reserve value is invented when unavailable. Human-readable legends identify solar, home load, ESS charge/discharge, grid import/export, measured SOC, forecast SOC, reserve glide, and price series. Current confirmed Amber prices remain on the main view; raw Va rationale and hedge/wait comparisons are in Diagnostics. `grid_power` is optional and display-only: positive means import, negative means export. It never supplies a Vo/Va decision input. Forward bars are illustrative physical baseline values, not an actual Va schedule.

A neutral evaluation is distinct from pending, blocked, exception-only preview, and a previous-slot result. Read the same-slot resolver status and executor/readback status separately. A preview is not an authorized controller decision.

### Where to make changes

- Plan workspace and At home show measured/forecast context and decisions. A disarmed advisory forecast is not proof of a command or fresh device readback.
- EV & AC is the planning view. Choose start/target **EV SoC** or duration for a one-off EV forecast, and select a Sydney-local start within the next 24 hours at 15-minute increments with the existing minimum lead time. Stage and commit an explicit one-off forecast. Use the separately enabled weekday recurring forecast rows for regular plans; staging does not activate them until Apply succeeds.
- Controls provides ARM, Release/DISARM and the manual inverter profiles. Its other fields show applied configuration only; edit those values in Settings.
- Settings is where configuration variables are staged and deliberately applied: reserve and price policy, PV corrections, EV calibration and the morning AC cutoff. Price and fractional calibration steps are 0.01; reserve, sell cutoff and EV SoC use whole percentages. Configure the usual morning AC shutoff, whether automated or manual; blank defaults to 07:30. This is a forecast boundary, not an appliance command. AC automation remains weather-based with current-day manual expectations.
- Diagnostics exposes data quality, calculation and execution status separately. A cached final SAFE handoff readback is historical after DISARM, not a claim that an external controller has left the inverter in SAFE.

## Safety and degraded inputs

- **SOC:** a valid, available numeric SOC is always required for physical inventory and control. A fresh SOC report qualifies directly. If its report ages beyond 120 seconds while the value remains valid and available, a fresh positive `soc_liveness` gateway metric in milliseconds, when explicitly configured, takes precedence over the optional same-plant `battery_power` proxy. A configured but stale or invalid `soc_liveness` metric does not fall back to `battery_power`. If `soc_liveness` is not configured, a fresh valid `battery_power` reading can qualify the held SOC. Neither metric supplies an SOC value or rewrites the actual SOC timestamp; both provide liveness evidence only. No additional polling is introduced.
- **PV:** missing or stale measured PV suppresses the measured-PV adjustment and learning sample. A valid forecast may still be used; missing measured PV is not converted to zero.
- **Load and AC:** these feed current load/AC adjustments and qualified profile learning. A valid, available, finite numeric value remains in the held-state Recorder aggregate after its live-dispatch freshness window, even when unchanged; it does not qualify for a current adjustment or control. Invalid, unavailable, absent, future-dated, and transport-gap observations do not qualify. Load and AC live-dispatch freshness windows are 120 and 300 seconds respectively.
- **Forecast:** Solcast forecast arrays must contain valid timestamped numeric points. No missing intervals are invented or extrapolated.
- **Prices:** Va economic selection needs a coherent confirmed Amber import/feed-in pair for the same current interval. Estimate-only or mismatched legs are not confirmation. Vo physical quantities and read-only diagnostics can remain visible.
- **Grid state:** the required `grid` role is textual connection state, not grid power. Unknown or invalid state blocks economic control.
- **Plant authority and faults:** remote EMS authority, running state, alarms, SAFE/readback, limits, arm, and ownership gates remain independent. A healthy value in one role cannot bless a stale or invalid role in another.
- **Weather:** optional fallback, dew point, humidity, and room temperature affect only the adjustment that uses them. Omission suppresses that adjustment rather than inventing a value.

TYN’s independent safety checks do not replace inverter protection. Do not use the dashboard as proof of physical actuation.

## Profile learning and migration

A clean install needs seven complete local days of HA Recorder hourly power statistics. After 04:00 local time the App requests the settled seven local days ending at midnight from the bound total load, AC and optional native EV power sensors, explicitly in kW. This uses a separate authenticated read-only request off the dispatch and heartbeat paths. It verifies the exact hourly boundaries, power-unit metadata and finite numeric means (including legitimate zero), then subtracts measured EV load before the existing AC adjustment. With no configured EV meter pair, measured total load is used without any synthetic EV subtraction; configure the native pair if separately measured EV use should be excluded. A configured EV sensor with missing or invalid statistics makes the entire read incomplete. The seven-day UTC hour count may be 167 or 169 on daylight-saving transitions. No missing hour is invented, and only the resulting 24 means and existing dates are retained. If HA Recorder is incomplete or unreachable, retain the previously dated complete profile, if any; retry the failed read after a genuine reconnect or the next eligible date. Live-dispatch freshness rules remain unchanged.

For a deliberate import from an existing setup, use only the documented one-time 39-role `legacy_bindings` map (plus the optional paired manual heat/cool aliases where applicable). The map is a snapshot source; it is not read continuously and does not import arm state or control authority. Never create legacy helpers just for a clean installation.

A dated `profile_seed` is a separate optional route. It must match `PROFILE_SEED.example.json`, including 168 aligned Recorder records, actual trace reference, statistic IDs, Sydney local-day boundaries, and a verified formula. It cannot independently prove that the supplied external trace is genuine. Clear `profile_seed` after the app records its validated one-time receipt.

## Native input recovery

When the HA input subscription disconnects, TYN retains durable ARM intent, reconciles SAFE according to existing authority rules and retries with bounded backoff. The reconnected subscription starts with fresh native states; missing inputs remain missing. Recovery does not replay old dispatch commands, bypass manual guards, or grant authority after DISARM. After fresh input processing resumes, a separate read-only worker reconstructs eligible adaptive PV history from HA Recorder; the daily load profile also uses authoritative Recorder means. Failed or incomplete evidence does not overwrite a previously qualified model or complete dated profile. Forecast validity and safety gates still apply.

## Common troubleshooting

| Symptom | Check |
|---|---|
| Startup rejects bindings | Compare exact key set, entity domain, uniqueness, state, unit, timestamps, and forecast attributes with `BINDINGS.md`. |
| Va is blocked while Vo appears | Check confirmed same-slot Amber buy/FIT pair, grid state, SOC, alarms, authority, and readback. |
| Profile remains incomplete | Verify seven complete local days of HA Recorder hourly means for the bound load and AC sensors, plus EV power when configured; check power units and aligned coverage. Missing or invalid statistics retain the last complete dated profile rather than fabricate a value. |
| SOC appears stale | Verify the SOC entity is numeric, available and correctly mapped. If `soc_liveness` is configured, check for a positive millisecond value and a report less than 120 seconds old; that binding takes precedence and an invalid configured metric does not fall back to battery power. If it is omitted, check that the same-plant `battery_power` report is fresh, in W, and within its documented range. Neither proxy refreshes the SOC timestamp. |
| Chart has a gap | Check whether the optional display binding is absent, stale, or invalid. Do not treat a gap as zero. |
| Upstream entity is unavailable | Fix the owning integration or mapping. Do not create a substitute helper with a similar name. |
| Dashboard status differs from device | Compare actual HA state/readback and App log. Dashboard labels or command acknowledgements alone do not prove physical state. |

Keep observe-only while investigating. If the system was commissioned, use the runbook to request SAFE, verify actual readbacks, and preserve single-writer ownership.

## Restart and arm intent

On first install or absent/corrupt persisted intent, the App is disarmed. Following a normal restart, the previous durable operator ARM/DISARM preference is retained. Saved ARM is only a request to re-evaluate: startup must establish verified SAFE and pass fresh authority, price, grid and device checks before applying commands. Old command/override authority is never replayed. Explicit DISARM persists independently using a fail-closed marker if SQLite cannot write; if both storage paths fail, the current process remains disarmed and reports a persistence fault, but persistence across a restart cannot be guaranteed.

Validated settings are staged and explicitly applied without disarming the controller. A verified active profile normally has a dirty journal; this is not a pending SAFE release. Applying a valid draft preserves operator intent and the currently verified device profile, invalidates obsolete physical precompute and schedules the next ordinary serialized evaluation. In completed DISARM it refreshes the advisory calculation without reactivating the actuator executor or heartbeat. Pending SAFE recovery and stale draft token checks remain.

In Settings → Price thresholds, Curtailment threshold sets the minimum feed-in tariff for ordinary export (AUD/kWh, nonnegative, $0.01 increments; default $0.01/kWh). Below that value ordinary export is inhibited. Stage it, review the draft, then Apply; the active value is shown in Controls. Changing it does not disarm the controller or change the separate exceptional-export and negative-import thresholds. An old automatic authorization is invalid for the new threshold; the independent heartbeat verifies SAFE and normal economic evaluation obtains fresh authorization. Existing manual profile rules remain unchanged. The numeric revision is internal, not displayed in Settings or its confirmation. Overview omits the redundant Up Next banner; the reserve and manual schedule remain available in their existing views and state contract.

Dashboard clocks use local schedule time (Australia/Sydney), without redundant timezone suffixes. Selectable EV starts retain their ISO offsets even when the autumn clock change repeats a local wall time.

ARM is the operator's intent to enable controller/manual control. SAFE is a
physical operating state and can occur while ARM intent remains. When ARM is
true, the operator may select a manual profile even if economic inputs are
invalid or unaccepted; automatic decisions remain SAFE until their inputs
qualify. Manual selections use the same serialized executor and readback path,
and cannot bypass actual authority/ownership checks, plant faults, off-grid
restrictions, equipment protections, fixed device limits, SOC reserve rules
for export, or profile expiry. Standby, charge and export selections expire
after ten minutes, with a verified SAFE transition before later automatic reevaluation; self-consume remains selected until changed; Automatic
returns to controller decisions.

Explicit DISARM clears manual selection and requests a final verified SAFE.
If SAFE is not verified, the release remains pending for retry. Once SAFE is verified, TYN enters observer operation: telemetry, profiles, forecasts, Vo/Va advisory calculations and normal data collection continue, but neither the actuator executor nor its independent heartbeat is scheduled. Independently, executor and heartbeat entry points reject actuation after completed DISARM even if accidentally invoked. Do not mistake a cached final SAFE readback for the current inverter state. An unverified final SAFE handover remains pending and retries; only verified release ends actuation. Durable ARM/DISARM intent is retained across restart; a saved ARM is re-evaluated from fresh inputs and does not replay an old command or manual profile. To stop the running TYN process, use the normal Home Assistant App Stop control.

## Operational logs and diagnosis

The Supervisor App log uses UTC timestamps. Each physical Vo precompute is logged at its target interval and its readiness; each confirmed import/feed-in pair has a `confirmed_cycle` record for the advisory or actual executor result. A change in controller authority, decision source, economic intent, profile mode/export enabled state, gate or verification can add a second record for the same price pair. In particular, an observer advisory is not an executor result and must not suppress a later ARM execution in that interval. Identical outcomes on ordinary observation wakes are not reprinted.

Read `vo` as the actual physical result (`complete`, `invalid`, or `not_evaluated`), separately from `vo_precompute`, which describes an optional earlier calculation. The four physical quantities are logged as `q1_kwh` through `q4_kwh`; `unavailable` is not zero. `va` describes the resolver result, `va_result` the current assessment, and `va_intent`/`va_reason`/`va_quantity_kwh` describe the economic decision where available. Manual or exceptional policy paths may bypass Vo/Va; inspect `executor_gate` and `profile`. `verified=True` and `command_id` identify a current authorized economic executor target with independently verified readback. A successfully verified manual profile is logged separately (`decision_source=manual`, `manual_verified=True`) without relabelling the preceding Vo/Va evaluation; a manual selection has its own log even if no confirmed market pair exists. Readback fields are cached observations from the actual control reads, with their observation timestamp; these logs never request another device read. DISARM reports only its read-only advisory profile, does not claim physical readback, and explicitly shows `heartbeat=skipped_disarmed`.

The independent 30-second heartbeat emits `heartbeat_check` periodic summaries with outcome, authority, gate, check duration, scheduled lateness, and missed deadlines. A changed critical outcome or actual SAFE verification is logged immediately; repeated critical checks and non-pass outcomes are counted in the next periodic summary to avoid per-wake spam. A completed DISARM parks the heartbeat and emits one `heartbeat_skipped` record rather than running a diagnostic timer. This is not a failure. A normal re-arm resumes checks on a fresh schedule. None of these log records changes writer authority or adds actuator commands.

App log output uses a bounded, non-blocking queue (1,024 pending records) so an unavailable or slow stdout sink cannot block either controller or heartbeat. If output falls behind, diagnostic records are dropped rather than delaying safety; `operational_log_backpressure` reports the count when output resumes. Shutdown drains the queue opportunistically with a bounded wait. Retained heartbeat diagnostics remain process-local and are distinct from the Supervisor log. Do not use log presence alone as proof of physical state; check actual readback and active authority. Logs contain bounded operational values, not credentials, HA entity IDs or raw entity payloads.

## Controller health warnings

TYN records bounded health transitions from existing runtime state. Each genuine fault category sends an initial warning after its existing qualification/debounce, a reminder no faster than `health_fault_reminder_minutes` (default 30), and one recovery message when it clears. Repeated samples within the configured interval do not repeat alerts. One reminder cursor per active category is stored separately from the existing warning state, which remains compatible with Version 1.0.7. The missed-cycle timer follows retained arm intent and controller availability across price rollovers and verified SAFE/re-arm transitions. Valid intentional manual control pauses economic expectations, while genuine physical and readback faults remain actionable. Explicit DISARM resets its grace; an ordinary resume needs a newer completed executor Vo/Va cycle. Input-stream interruptions are separately monitored; a fresh reconnect receives the normal economic grace period. `health_notifications_enabled` controls these transitions and planned-EV overrun warnings independently of `legacy_notifications_retired`, which only covers legacy TYN EV start/stop messages. Configure `notify_target_kind: entity` for `notify.send_message` entity targets (the v1.0.0 behavior), or `service` for a legacy notify service alias from the HA service catalog; the latter calls only that configured `notify` service with title and message. A separate in-process health watchdog also detects a live App with no committed native input processing for at least 60 seconds. It logs confirmed failures and uses the configured notify service independently of the native event loop and heartbeat. It probes Core availability only during unresolved input faults before attempting notification; if Core is down, notification is deferred until reachable. Uncertain notification attempts are rate-limited, and recovery follows a fresh subscription and committed processing, not simply a running process. A small App-owned receipt retains the unresolved episode across restarts; it contains no household measurements. The external app-running monitor remains responsible for detecting a stopped process, and a full Core outage cannot deliver a Core-hosted notification until Core becomes reachable. The release adds no HA entities or control gates and does not retain persistent long-term diagnostic history. Version 1.1.2 retains time-stamped in-memory heartbeat diagnostics for a rolling 72 hours; this includes periodic and critical-check execution records and SAFE verification records. The missed-deadline total and most recent error remain aggregate diagnostics. These records are process-local and are not a second persistent history store.


## Numeric actuator target and readback precision

TYN canonicalizes numeric device setpoints to at most two decimal places before transmission and uses that same canonical value in authorization and readback comparisons. Positive numeric readback may differ by up to and including 0.01 in native units. Commanded SAFE zero and mode must still match exactly; physical bounds, ownership, authority and other safety checks are unchanged. The numerical setpoint precision correction does not alter the economic formulas.

## Recorder maintenance

Version 1.1.2 retains the earlier changes that avoid rewriting unchanged persisted state and retains all new timestamped measurements, quality, corrected price intervals and safety/audit transitions. Climate pruning runs at startup and hourly thereafter, retaining the existing two-day reporting window (physical rows may remain for up to one additional hour during normal operation). A process interruption or rolled-back transaction does not carry a completed pruning marker forward. This does not change the separate telemetry retention or live freshness rules.

## Native input reconnection

Transient Core/WebSocket disconnects retry using a fresh authenticated subscription and initial native state reads, with interruptible delays of 1, 2, 4, 8, 15, 30 and at most 60 seconds. An absent entity remains unavailable until its new reports arrive; old connection values never confer fresh authority. Disconnect retains the explicit operator ARM preference but revokes the stale active command through the existing SAFE/readback path. Reconnect applies the existing authority gates before any new dispatch; a completed explicit DISARM remains a completed release with no device commands. Unknown protocol, authentication or invariant failures are logged and not blindly retried.
