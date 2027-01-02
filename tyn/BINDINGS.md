# Entity bindings reference — Version 1.1.1

Paste each map as a JSON object string in the matching App configuration option. Use **Developer Tools → States** to choose actual IDs and verify units, states, timestamps, and forecast attributes. All example IDs below are generic placeholders. Never copy a display name into a binding. All required native keys must be present and IDs must be unique. `fallback`, `dew`, `humidity`, `room`, `battery_power`, `grid_power`, `ev_power`, `ev_energy`, and `soc_liveness` are optional; the two EV bindings must be supplied together. A clean start leaves `legacy_bindings` as `{}`; only an intentional one-time import uses the complete 39-key legacy map, with an optional paired AC override extension. Six control bindings are commissioning-only.

Version 1.1.1 adds no native or commissioning-only roles. Recurring EV forecasts are app-owned settings, not HA actuator bindings. After verified DISARM, native observations and advisory calculations continue with actuator executor and heartbeat inactive; an unverified SAFE release remains subject to the existing safety retry.

## PV shading geometry (no additional binding)

When the app-owned shade model is enabled, startup makes one authenticated read of Home Assistant’s built-in `zone.home` state and validates its `latitude` and `longitude` attributes. The values remain in memory only; they are not added to the 31-key native binding map, stored in the package, or polled on a schedule. The shading function uses the retained legacy NOAA solar-position and horizon-mask calculation. If `zone.home` is missing or its coordinates are invalid, the shade learner remains unqualified and the forecast stays explicitly raw; the app does not invent coordinates.

## Native input roles (31 total; 22 required, 9 optional)

| Key | Meaning / expected source | Domain, units or values | Example | Verify |
|---|---|---|---|---|
| `ac` | Air-conditioning electrical load observation for the AC/EV load model | sensor; kW | `sensor.example_ac` | Numeric, nonnegative kW; a valid unchanged value may contribute to held-state Recorder/profile aggregates beyond its 300-second live-dispatch freshness window, but does not qualify for current AC/EV adjustments. Invalid, unavailable, absent, future-dated, or transport-gap samples do not qualify. Stale AC alone does not invalidate SOC/grid plant status. |
| `alarms` | Inverter alarm state | sensor; recognized no-alarm/clear state | `sensor.example_alarms` | Inspect current textual state; unknown/fault blocks economics |
| `api` | HA/plant API health | sensor; OK/healthy state | `sensor.example_api` | Current healthy state |
| `backup` | Backup reserve setting | number; % | `number.example_backup` | Numeric percent matches inverter setting |
| `battery_power` | Same-plant signed battery-power observation used only as an SOC liveness proxy | sensor; W | `sensor.replace_with_battery_power` | Negative discharge / positive charge; finite within ±50,000 W and HA report under 120 seconds old |
| `bom` | BOM weather forecast provider | weather; attributes temperature and forecast | `weather.example_bom` | Fresh weather forecast attributes |
| `buy` | Amber import price | sensor; AUD/kWh; current interval attributes start_time/end_time/estimate | `sensor.example_buy` | Confirmed current interval, finite value |
| `cycle_meter` | Cumulative battery cycle/energy reference | sensor; kWh | `sensor.example_cycle_meter` | Monotonic cumulative kWh |
| `dew` | Dew point | sensor; °C | `sensor.example_dew` | Numeric °C and fresh |
| `ems` | Native EMS work mode | sensor; known mode text | `sensor.example_ems` | State matches documented EMS mode |
| `fallback` | Fallback weather provider | weather; temperature/forecast attrs | `weather.example_fallback` | Valid current temperature/forecast |
| `field` | Solcast forecast field selector | select; estimate | `select.example_field` | Select raw estimate field, not inverter mode |
| `fit` | Amber feed-in price | sensor; AUD/kWh; interval attrs | `sensor.example_fit` | Confirmed current interval and estimate=false |
| `grid` | Grid connection state (not grid power) | sensor; `On Grid`, `Off Grid (auto)`, or `Off Grid (manual)` | `sensor.example_grid` | Inspect exact state text; unknown/other states block economics |
| `grid_power` | Optional signed plant grid-meter power for dashboard charts only; never a Vo/Va input | sensor; W; positive import, negative export | `sensor.example_grid_power` | Fresh finite value within ±50,000 W for a current sample. True zero is retained. Missing/stale values remain chart gaps and do not affect decisions. |
| `soc_liveness` | Optional native gateway report for qualifying held SOC | sensor; positive finite milliseconds (ms), recent report | `sensor.replace_with_gateway_modbus_read_latency` | Configure the gateway’s regularly updating communication metric. It preserves the actual SOC reading and timestamp; a stale or unavailable configured metric cannot renew it. |
| `ev_power` | Optional direct upstream EV charger/circuit instantaneous power for actual session reporting and load decomposition | sensor; W or kW, nonnegative | `sensor.example_ev_power` | Use the existing native power entity for the EV charger/circuit. A real unchanged state and true zero are valid. Configure together with cumulative `ev_energy`. Do not infer it from whole-home load minus AC or create a TYN meter. |
| `ev_energy` | Optional direct upstream cumulative EV energy meter | sensor; Wh or kWh, nonnegative | `sensor.example_ev_energy` | Use the verified cumulative energy source; an independently owned HA integration meter may supply this companion reading. Configure together with `ev_power`. A reset is reported as a gap and does not create energy. |
| `humidity` | Relative humidity | sensor; % | `sensor.example_humidity` | 0–100 percent |
| `load` | Total household/site load observation for current EV/load adjustments | sensor; W | `sensor.example_load` | Includes the established household total boundary; do not choose EV-excluded base load. A valid unchanged numeric value can contribute to held-state Recorder/profile aggregates after its 120-second live-dispatch freshness window; it is not a fresh current-load adjustment. Invalid, unavailable, absent, future-dated, or transport-gap samples do not qualify. |
| `poll` | Solcast poll/issue timestamp | sensor; ISO timestamp | `sensor.example_poll` | Valid past poll time; inspect source update |
| `power_now` | Solcast current PV power | sensor; W | `sensor.example_power_now` | Power-now reading, fresh; not a forecast array |
| `pv` | Plant/net PV power observation for the PV adjustor | sensor; W | `sensor.example_pv` | Plant PV boundary; distinguish string/gross PV and Total PV. A missing or stationary report suspends the measured-PV adjustor only; it is not replaced with zero and does not by itself invalidate fresh SOC/grid state. |
| `remote` | Remote EMS authority | switch; on/off | `switch.example_remote` | Must reflect actual remote authority |
| `room` | Indoor room temperature | sensor; °C | `sensor.example_room` | Fresh numeric °C |
| `running` | Plant running state | sensor; recognized normal/running state | `sensor.example_running` | Current normal state |
| `soc` | Battery state of charge | sensor; % | `sensor.example_soc` | Finite 0–100%, fresh |
| `third` | Third Solcast PV channel power | sensor; W | `sensor.example_third` | Correct physical PV channel, fresh |
| `today` | Solcast today forecast energy | sensor; kWh | `sensor.example_today` | Forecast energy value/attributes, not measured PV |
| `tomorrow` | Solcast tomorrow forecast energy | sensor; kWh | `sensor.example_tomorrow` | Forecast energy value/attributes |
| `voltage` | Inverter/site voltage used by EV estimate | sensor; V | `sensor.example_voltage` | Fresh plausible voltage |

The 22 required roles are all table keys except `fallback`, `dew`, `humidity`, `room`, `battery_power`, `grid_power`, `ev_power`, `ev_energy`, and `soc_liveness`. Optional roles may be omitted from `native_bindings`; do not substitute a legacy helper for an absent optional upstream source. Missing optional weather/environment observations simply suppress the related weather adjustment. Forecast arrays must be the original forecast attributes with timestamps and numeric points; do not replace them with current values or invent missing intervals. The PV forecast binding `field` selects `estimate`. Amber `buy`/`fit` require coherent confirmed same-slot legs; estimates are not confirmation. `native_bindings.example.json` shows all 31 roles; remove any unavailable optional entries before pasting the JSON string. `grid_power` is read-only presentation data and cannot trigger planning or device writes.

## Legacy migration inputs (39)

This map is optional and is only for preserving settings/learning from an existing prior setup. Do not create these helpers for a clean installation. Leave `legacy_bindings` as `{}` unless deliberately importing; if used, provide all 39 required entries with exact existing IDs and validated values. A partial or invalid map fails startup before the app begins. After the atomic import, the app uses its own `/data` state and does not read these entities again.

Two additional aliases are optional as a pair: `manual_heat` and `manual_cool` (`input_boolean`, on/off). Include both only when migrating an existing install and preserving its same-day AC forecast override matters. Their HA `last_changed` timestamp must fall on the current Australia/Sydney calendar date; this migration rule uses a fixed Sydney regional day boundary. Missing or older timestamps import as off. These flags affect the AC forecast only; they never import arm state or an inverter command. TYN stores the local-day marker internally and clears it at the next local-day boundary. A clean install does not need either helper.

Optional extension fragment (add both keys to the complete 39-key object):

```json
{
  "manual_heat": "input_boolean.example_manual_heat",
  "manual_cool": "input_boolean.example_manual_cool"
}
```

| Key | Existing helper meaning | Domain / stored form | Example | Validate |
|---|---|---|---|---|
| `a_start` | reserve schedule A start | input_datetime; time | `input_datetime.example_a_start` | Check current helper state, exact option/value and existing unit before mapping. |
| `a_reserve` | reserve schedule A target | input_number; % | `input_number.example_a_reserve` | Check current helper state, exact option/value and existing unit before mapping. |
| `b_start` | reserve schedule B start | input_datetime; time | `input_datetime.example_b_start` | Check current helper state, exact option/value and existing unit before mapping. |
| `b_reserve` | reserve schedule B target | input_number; % | `input_number.example_b_reserve` | Check current helper state, exact option/value and existing unit before mapping. |
| `c_start` | reserve schedule C start | input_datetime; time | `input_datetime.example_c_start` | Check current helper state, exact option/value and existing unit before mapping. |
| `c_reserve` | reserve schedule C target | input_number; % | `input_number.example_c_reserve` | Check current helper state, exact option/value and existing unit before mapping. |
| `glide` | backup glide enabled | input_boolean; on/off | `input_boolean.example_glide` | Check current helper state, exact option/value and existing unit before mapping. |
| `cutoff` | normal stored-sale SOC cutoff | input_number; % | `input_number.example_cutoff` | Check current helper state, exact option/value and existing unit before mapping. |
| `negative` | negative import threshold | input_number; AUD/kWh | `input_number.example_negative` | Check current helper state, exact option/value and existing unit before mapping. |
| `spike` | export spike threshold | input_number; AUD/kWh | `input_number.example_spike` | Check current helper state, exact option/value and existing unit before mapping. |
| `evening` | evening AC planning preference | input_boolean; on/off | `input_boolean.example_evening` | Check current helper state, exact option/value and existing unit before mapping. |
| `heating` | heating mode preference | input_boolean; on/off | `input_boolean.example_heating` | Check current helper state, exact option/value and existing unit before mapping. |
| `cooling` | cooling mode preference | input_boolean; on/off | `input_boolean.example_cooling` | Check current helper state, exact option/value and existing unit before mapping. |
| `ev` | EV session detector enabled preference | input_boolean; on/off | `input_boolean.example_ev` | Check current helper state, exact option/value and existing unit before mapping. |
| `ev_start` | EV session start timestamp | input_datetime; time | `input_datetime.example_ev_start` | Check current helper state, exact option/value and existing unit before mapping. |
| `ev_end` | EV session planned/end timestamp | input_datetime; time | `input_datetime.example_ev_end` | Check current helper state, exact option/value and existing unit before mapping. |
| `ev_kw` | EV estimate/calibration setting | input_number; kW or configured numeric | `input_number.example_ev_kw` | Check current helper state, exact option/value and existing unit before mapping. |
| `profile` | load profile JSON | input_text; JSON | `input_text.example_profile` | Check current helper state, exact option/value and existing unit before mapping. |
| `shade` | PV shade learning enabled | input_boolean; on/off | `input_boolean.example_shade` | Check current helper state, exact option/value and existing unit before mapping. |
| `adaptive` | adaptive PV learning enabled | input_boolean; on/off | `input_boolean.example_adaptive` | Check current helper state, exact option/value and existing unit before mapping. |
| `shaded` | learned shade correction JSON | input_text; JSON | `input_text.example_shaded` | Check current helper state, exact option/value and existing unit before mapping. |
| `raw` | raw learned PV state JSON | input_text; JSON | `input_text.example_raw` | Check current helper state, exact option/value and existing unit before mapping. |
| `observed` | observed/learned PV state JSON | input_text; JSON | `input_text.example_observed` | Check current helper state, exact option/value and existing unit before mapping. |
| `amps` | charger current calibration | input_number; A | `input_number.example_amps` | Check current helper state, exact option/value and existing unit before mapping. |
| `factor` | EV energy calibration factor | input_number; scalar | `input_number.example_factor` | Check current helper state, exact option/value and existing unit before mapping. |
| `active` | EV session active marker | input_boolean; on/off | `input_boolean.example_active` | Check current helper state, exact option/value and existing unit before mapping. |
| `meter` | active EV meter baseline/accumulator helper | input_number; kWh | `input_number.example_meter` | Check current helper state, exact option/value and existing unit before mapping. |
| `session_start` | EV session start time | input_datetime; time | `input_datetime.example_session_start` | Check current helper state, exact option/value and existing unit before mapping. |
| `session_energy` | EV accumulated session energy | input_number; kWh | `input_number.example_session_energy` | Check current helper state, exact option/value and existing unit before mapping. |
| `continuation` | EV continuation preference | input_select; configured option | `input_select.example_continuation` | Check current helper state, exact option/value and existing unit before mapping. |
| `phase` | AC phase/state preference | input_select; configured option | `input_select.example_phase` | Check current helper state, exact option/value and existing unit before mapping. |
| `sustain` | hot-weather AC sustain preference | input_boolean; on/off | `input_boolean.example_sustain` | Check current helper state, exact option/value and existing unit before mapping. |
| `elevated_event` | validated elevated-appliance learned event JSON | input_text; JSON | `input_text.example_elevated_event` | Check current helper state, exact option/value and existing unit before mapping. |
| `ev_target_soc` | EV target SOC | input_number; % | `input_number.example_ev_target_soc` | Check current helper state, exact option/value and existing unit before mapping. |
| `ev_start_soc` | EV starting SOC preference | input_number; % | `input_number.example_ev_start_soc` | Check current helper state, exact option/value and existing unit before mapping. |
| `ev_duration` | EV plan duration | input_number; minutes/h per existing helper | `input_number.example_ev_duration` | Check current helper state, exact option/value and existing unit before mapping. |
| `ev_energy_per_soc` | EV energy-per-SOC calibration | input_number; configured numeric | `input_number.example_ev_energy_per_soc` | Check current helper state, exact option/value and existing unit before mapping. |
| `ev_method` | EV planning method | input_select; configured option | `input_select.example_ev_method` | Check current helper state, exact option/value and existing unit before mapping. |
| `ev_start_time` | EV plan start-time option | input_select; configured option | `input_select.example_ev_start_time` | Check current helper state, exact option/value and existing unit before mapping. |

A fresh install instead seeds an internal conservative policy, an empty untrained PV learner, and a zero-valued 24-hour load profile with completeness set to zero. It does not invent history. The dashboard remains available, but incomplete recorder history cannot authorize an economic decision.

The legacy map is a snapshot source only. It does not import arm state, manual dispatch, prices, timers, or authority. The `meter` and `session_energy` roles are distinct: the active meter baseline is the cumulative reporting baseline; session energy is the current/accumulated session value. Do not swap them. JSON-valued `input_text` entries must contain valid legacy-format JSON.

## Sigenergy actuator contract

The reference installation uses Sigenergy SigenStor with sigenergy2mqtt. The current production executor is written for Sigenergy EMS control; no compatibility with other inverter brands or universal Sigenergy model/firmware coverage is claimed. Another Sigenergy owner can supply the six existing entity IDs through `control_bindings` without rewriting the mapping only if the actual option strings, command semantics, units, limits and readbacks match this contract.

The five mode option strings are fixed in [runtime_types.py](runtime_types.py):

| Internal mode | Exact Sigenergy EMS select option |
|---|---|
| `self` | Maximum Self-consumption (Default) |
| `sell` | Command Discharging (Output power from PV first) |
| `grid` | Command Charging (Consume power from the grid first) |
| `buy` | Command Charging (Consume power from the PV first) |
| `standby` | Standby |

The source currently validates numerical commands/readbacks against the following absolute software ceilings: export 10 kW, PCS 12 kW, ESS charge 16.8 kW, ESS discharge 19.2 kW; backup reserve 0–100%. The safe operating limits of each installed system are specific to its actual equipment, firmware, electrical connection, inverter and battery configuration. Verify the real limits and supported resolution of each bound number entity and configure policy accordingly; these ceilings are not universal Sigenergy specifications or recommended operating setpoints. The control alias map binds existing entities, not alternative mode strings or new source validation ceilings; if the installed system needs different semantics or ranges, adapt and validate the source before commissioning.

Read and verify the actual option, domain, unit, limit and readback for every alias. Do not guess a similar match or enable commissioned control before the human-approved single-writer handover.

## Control aliases (commissioning only, six)

| Key | Control meaning | Domain/unit | Example | Verification |
|---|---|---|---|---|
| `mode` | Native EMS mode selector | select; documented mode option | `select.example_mode` | Verify actual readback and range/resolution against device documentation. Keep this map empty during observe-only install. |
| `export` | Grid export limit | number; kW | `number.example_export` | Verify actual readback and range/resolution against device documentation. Keep this map empty during observe-only install. |
| `pcs` | PCS/grid conversion limit | number; kW | `number.example_pcs` | Verify actual readback and range/resolution against device documentation. Keep this map empty during observe-only install. |
| `charge` | ESS charge limit | number; kW | `number.example_charge` | Verify actual readback and range/resolution against device documentation. Keep this map empty during observe-only install. |
| `discharge` | ESS discharge limit | number; kW | `number.example_discharge` | Verify actual readback and range/resolution against device documentation. Keep this map empty during observe-only install. |
| `backup` | Backup reserve limit | number; % | `number.example_backup_control` | Verify actual readback and range/resolution against device documentation. Keep this map empty during observe-only install. |

## App options and validation

Enter these 12 keys in **Settings → Apps → TYN Power Controller → Configuration** before starting. Paste the JSON text into the matching string fields (do not paste it into a dashboard action). All options are defined in `config.yaml`: `app_mode` is `observe_only` or `commissioning`; `ownership_handover_verified` is boolean; `native_bindings`, `control_bindings`, `legacy_bindings`, and `profile_seed` are JSON strings; `ev_reporting_enabled`, `legacy_notifications_retired`, and `health_notifications_enabled` are booleans; `ev_reporting_enabled` remains accepted for persisted-configuration compatibility and does not publish a TYN EV sensor; `health_notifications_enabled` independently controls TYN health transitions and planned-EV overrun notifications; `health_fault_reminder_minutes` sets the reminder interval for persistent health faults (default 30, range 30–1440 minutes); `legacy_notifications_retired` controls only the legacy TYN EV start/stop notification path. `notify_service` names the single configured target, such as generic `notify.example_target`; `notify_target_kind` defaults to `entity` for v1.0.0 compatibility, or can be `service` for a legacy HA service alias such as `notify.example_mobile`. Entity targets call `notify.send_message` with `entity_id`; legacy services call only the configured `notify` service with `title` and `message`. Defaults are observe-only, handover false, all maps and `profile_seed` `{}`, optional `battery_power`, EV meter and `soc_liveness` roles omitted unless configured, EV notifications retired false, health notifications enabled, service empty, and target kind `entity`. The clean-start example is `native_bindings.example.json` plus `legacy_bindings` = `{}` and `control_bindings` = `{}`. For initial startup, validate required native entries and keep `legacy_bindings` as `{}` unless a complete one-time migration is intended; keep control `{}`. Leave `profile_seed` `{}` except for a proven dated Recorder seed; its schema and private-field workflow are in `SETUP_GUIDE.md` and `PROFILE_SEED.example.json`. Each map must have its exact key set, required domain, unique IDs and valid runtime state/attributes. Confirm health/status aliases use real current states and forecast fields carry valid timestamps. No IDs or per-site seed metadata should be pushed to Git.

### Optional battery-power proxy for SOC freshness

Map `battery_power` to a same-plant measured battery-power sensor. The input must be in W, finite, within ±50,000 W, available, not future-dated, and reported by Home Assistant less than 120 seconds ago. A valid SOC is still required: numeric 0–100%, available, and not future-dated. When the SOC state's own timestamp is under 120 seconds old, it qualifies directly. If that timestamp ages out while the SOC remains valid and available, the fresh battery-power report can qualify SOC through a separate 120-second evidence lease.

TYN preserves the actual SOC timestamp and age. It exposes `ha_state` or `battery_power_proxy` as the qualification source and shows the proxy evidence age separately. Battery power never supplies an SOC value or changes the SOC timestamp. An omitted or stale optional proxy leaves the original direct 120-second SOC rule in force. Do not map the PV forecast `power_now` binding, site load, grid power, or cumulative `cycle_meter` to this role. No MQTT subscription, broker connection, new entity/helper, or upstream configuration change is used.

This proxy establishes recent same-plant activity; it cannot prove that only the SOC state topic is still publishing if the SOC entity stays numeric and available while battery power continues to report. This bounded limitation is shown explicitly rather than presented as direct SOC freshness.

Since Version 1.0.3, a fresh positive native gateway latency report (ms), when `soc_liveness` is explicitly bound, takes precedence over the legacy battery-power proxy for qualifying otherwise valid held SOC. A stale or invalid configured `soc_liveness` metric does not fall back to battery power. The metric does not supply SOC or alter its timestamp; the direct SOC report and 120-second evidence lease remain unchanged. No additional polling or dispatch is triggered by ordinary valid metric updates.
