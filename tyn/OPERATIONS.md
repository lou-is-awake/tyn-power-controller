# Operation and troubleshooting — Version 1.01

## Read the dashboard

Vo is the physical volume view: the forecasted energy and plant constraints that make charging or discharging physically available. Va is the value view: how confirmed import and feed-in prices affect selection. A Vo opportunity can exist without Va selecting it. An unselected opportunity is not necessarily an error; inspect the price pair, reserve, SOC, forecast coverage, safety gates, and current inputs.

The two dashboard charts are explanatory. The power-balance chart shows signed forecast/observed quantities with SOC and reserve context. The grid-flow/price chart shows signed grid power if configured and the price legs. `grid_power` is optional and display-only: positive means import, negative means export. A true zero remains zero; missing or stale values are chart gaps. It never supplies a Vo/Va decision input. Forward bars are illustrative physical baseline values, not an actual Va schedule.

A neutral evaluation is distinct from pending, blocked, exception-only preview, and a previous-slot result. Read the same-slot resolver status and executor/readback status separately. A preview is not an authorized controller decision.

## Safety and degraded inputs

- **SOC:** valid current SOC is needed for physical inventory and control. An available numeric SOC reported within the direct freshness window qualifies directly. The optional same-plant `battery_power` role can provide a bounded freshness proxy for an unchanged but still-valid SOC state; it does not replace the SOC value or its timestamp. If the SOC entity is unavailable or invalid, the proxy does not make it valid.
- **PV:** missing or stale measured PV suppresses the measured-PV adjustment and learning sample. A valid forecast may still be used; missing measured PV is not converted to zero.
- **Load and AC:** these feed current load/AC adjustments and qualified profile learning. Stale readings are diagnostic only and do not count as current measurements or trained buckets.
- **Forecast:** Solcast forecast arrays must contain valid timestamped numeric points. No missing intervals are invented or extrapolated.
- **Prices:** Va economic selection needs a coherent confirmed Amber import/feed-in pair for the same current interval. Estimate-only or mismatched legs are not confirmation. Vo physical quantities and read-only diagnostics can remain visible.
- **Grid state:** the required `grid` role is textual connection state, not grid power. Unknown or invalid state blocks economic control.
- **Plant authority and faults:** remote EMS authority, running state, alarms, SAFE/readback, limits, arm, and ownership gates remain independent. A healthy value in one role cannot bless a stale or invalid role in another.
- **Weather:** optional fallback, dew point, humidity, and room temperature affect only the adjustment that uses them. Omission suppresses that adjustment rather than inventing a value.

TYN’s independent safety checks do not replace inverter protection. Do not use the dashboard as proof of physical actuation.

## Profile learning and migration

A clean install learns forward from qualified observations. It needs seven complete local days for a complete load profile; stale or invalid load/AC intervals do not count. Until then, profile-dependent forecast status remains incomplete.

For a deliberate import from an existing setup, use only the documented one-time 39-role `legacy_bindings` map (plus the optional paired manual heat/cool aliases where applicable). The map is a snapshot source; it is not read continuously and does not import arm state or control authority. Never create legacy helpers just for a clean installation.

A dated `profile_seed` is a separate optional route. It must match `PROFILE_SEED.example.json`, including 168 aligned Recorder records, actual trace reference, statistic IDs, Sydney local-day boundaries, and a verified formula. It cannot independently prove that the supplied external trace is genuine. Clear `profile_seed` after the app records its validated one-time receipt.

## Common troubleshooting

| Symptom | Check |
|---|---|
| Startup rejects bindings | Compare exact key set, entity domain, uniqueness, state, unit, timestamps, and forecast attributes with `BINDINGS.md`. |
| Va is blocked while Vo appears | Check confirmed same-slot Amber buy/FIT pair, grid state, SOC, alarms, authority, and readback. |
| Profile remains incomplete | Verify full seven-day qualified load/AC coverage and local alignment; stale buckets do not train. |
| SOC appears stale | Verify the SOC entity is numeric/available and correctly mapped. If using proxy, verify the same-plant battery-power sensor is fresh, in W, and within the documented range. |
| Chart has a gap | Check whether the optional display binding is absent, stale, or invalid. Do not treat a gap as zero. |
| Upstream entity is unavailable | Fix the owning integration or mapping. Do not create a substitute helper with a similar name. |
| Dashboard status differs from device | Compare actual HA state/readback and App log. Dashboard labels or command acknowledgements alone do not prove physical state. |

Keep observe-only while investigating. If the system was commissioned, use the runbook to request SAFE, verify actual readbacks, and preserve single-writer ownership.

## Restart and arm intent

On first install or absent/corrupt persisted intent, the App is disarmed. Following a normal restart, the previous durable operator ARM/DISARM preference is retained. Saved ARM is only a request to re-evaluate: startup must establish verified SAFE and pass fresh authority, price, grid and device checks before applying commands. Old command/override authority is never replayed. Explicit DISARM persists independently using a fail-closed marker if SQLite cannot write; if both storage paths fail, the current process remains disarmed and reports a persistence fault, but persistence across a restart cannot be guaranteed.

Validated settings are staged and explicitly applied without disarming the controller. A verified active profile normally has a dirty journal; this is not a pending SAFE release. Applying a valid draft preserves operator intent and the currently verified device profile, invalidates obsolete physical precompute and schedules the next ordinary serialized executor pass. Pending SAFE recovery and stale draft token checks remain.

## Controller health warnings

Version 1.01 records bounded health transitions from existing runtime state. Each category sends one warning when it becomes active and one recovery message when it clears; repeated samples do not repeat either message. The missed-cycle timer follows retained arm intent and controller availability across price rollovers and verified SAFE/re-arm transitions. Explicit disarm resets its grace; recovery requires a newer completed executor Vo/Va cycle. `health_notifications_enabled` controls these transitions and planned-EV overrun warnings independently of `legacy_notifications_retired`, which only covers legacy TYN EV start/stop messages. Configure `notify_target_kind: entity` for `notify.send_message` entity targets (the v1.00 behavior), or `service` for a legacy notify service alias from the HA service catalog; the latter calls only that configured `notify` service with title and message. The external app-running monitor remains responsible for detecting a stopped process. The release adds no HA entities or control gates.
