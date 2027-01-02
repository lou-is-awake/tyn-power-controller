# Setup and first start — Version 1.1.2

> **As-is, operator-configured reference implementation. Not recommended for plug-and-play installation.** No support commitment, promised updates or compatibility guarantee. Inspect, adapt and validate the code before commissioning. The licence defines reuse rights, not this operational guidance.

## Before installation

TYN is a Home Assistant Supervisor App for an operator who can identify upstream entities and verify their state, units, timestamps, and semantics. The package manifest targets amd64, requires Home Assistant API access, uses Supervisor ingress, and declares no host networking or host port.

Use the Apps repository or local Apps route through which Supervisor can access the source. Use the stable main branch for normal installations; the dev branch is for deliberate development testing only, with a single TYN installation and the same commissioning safeguards. A private fork requires separate authorized repository authentication. TYN is not an official Store listing. Follow [Home Assistant Apps documentation](https://developers.home-assistant.io/docs/apps/) for the currently supported installation workflows.

Before changing an existing installation, back up Home Assistant configuration and record current controller ownership. Do not install a second active writer.

## Required upstream data

Configure upstream integrations independently, then map their Home Assistant entities. The documented combination expects:

- Operator-configured plant telemetry exposed in Home Assistant, including SOC, plant/grid state, alarms, authority, load and PV roles.
- Confirmed Amber import and feed-in price entities with coherent same-interval attributes.
- Solcast forecast entities and the selected `estimate` field.
- A BOM weather entity.

This release uses Australia/Sydney for local display, schedule and day-boundary behavior. There is no install-time time-zone option. Dashboard labels omit timezone suffixes; EV start values retain their underlying ISO offsets. `ForecastSettings.timezone_name` is a source-level setting with an Australia/Sydney default; changing that field alone does not change all fixed Sydney consumers. These are entity-source expectations, not a bundled integration or general compatibility certification. `BINDINGS.md` lists each role, required domain, unit/value expectations, and whether it is optional. Optional fallback weather and environment roles may be omitted. Do not substitute guessed or similarly named entities.

The App configuration schema includes twelve options:

| Option | Default | Purpose |
|---|---|---|
| `app_mode` | `observe_only` | `observe_only` or `commissioning` |
| `ownership_handover_verified` | `false` | Explicit handover attestation |
| `native_bindings` | `"{}"` | JSON string for native entity map |
| `control_bindings` | `"{}"` | JSON string for commissioning-only write/readback aliases |
| `legacy_bindings` | `"{}"` | JSON string for optional one-time legacy import |
| `profile_seed` | `"{}"` | JSON string for optional validated profile import |
| `ev_reporting_enabled` | `false` | Retained for persisted-configuration compatibility; Version 1.1.2 does not publish a TYN EV sensor |
| `legacy_notifications_retired` | `false` | Notification migration guard |
| `health_notifications_enabled` | `true` | Independent health and planned-EV overrun notifications |
| `health_fault_reminder_minutes` | `30` | Persistent health warning repeat interval (30–1440 minutes); existing installations use 30 if omitted. |
| `notify_service` | `""` | Optional HA notification service name |
| `notify_target_kind` | `entity` | `entity` for a native `notify.*` entity (uses `notify.send_message`); `service` for a legacy service alias such as `notify.example_mobile` |

For initial startup, provide all 22 required native roles. Nine optional roles are `fallback`, `dew`, `humidity`, `room`, `battery_power`, `grid_power`, `ev_power`, `ev_energy`, and `soc_liveness`. EV power and cumulative energy must be supplied together; grid power is for charts only. `battery_power` and `soc_liveness` are independent optional evidence paths for qualifying a valid held SOC; neither supplies an SOC value. Keep control and legacy maps `{}` for a clean, observe-only install. Health notifications use their own option and the configured `notify_service`; they do not retire or replace the independent native EV start/stop notification owner. Keep `notify_target_kind: entity` for the v1.0.0 default. Set it to `service` only when the configured alias is an item in HA's notify service catalog rather than a `notify.*` entity. The service path is restricted to the configured `notify` alias and receives only `title` and `message`.

For actual EV metering, use the normal upstream charger/circuit instantaneous
power entity and its companion cumulative energy entity. Power accepts W or
kW; cumulative energy accepts Wh or kWh. Configure both for session energy
and live-load decomposition. If the charger only exposes power, an existing
independently owned HA integration may supply cumulative energy after you
verify its source, unit and cumulative behavior. Do not infer power from whole
home load minus AC, create a duplicate TYN sensor, or estimate actual session
energy from a plan. The pair is optional for EV-free setups; without it,
planning continues and actual EV session measurement is marked unavailable.
A valid unchanged power reading and a real zero are different from unavailable
data.

Examples in `native_bindings.example.json` use placeholders. Replace them with actual entity IDs after inspection. Do not commit real IDs or site-specific profile data.

## Install and start in observe-only mode

1. Confirm one controller owns writes. Back up HA and note current device settings/readbacks.
2. In Home Assistant **Settings → Apps → App store → ⋮ → Repositories → Add**, enter the repository URL accessible to Supervisor, then find TYN Power Controller and install it stopped. For a private repository that Supervisor cannot authenticate to, place the `tyn/` directory in the supported local Apps directory using authorized administrator access, reload the store and install from Local Apps. Never place credentials in repository URLs.
3. Set `app_mode` to `observe_only`, handover false, `control_bindings` `{}`, and `legacy_bindings` `{}` unless intentionally preserving a prior installation.
4. Enter the complete required native binding JSON from the verified HA entities. Validate states, units, freshness, and forecast attributes in Developer Tools → States.
5. Start manually. Check the App log and dashboard for healthy inputs and clear reasons for any blocked or incomplete state. Confirm no control service writes occur in observe-only mode.
6. Leave the app disarmed. Resolve errors at their actual upstream source; do not bypass validation with guessed mappings.

A fresh install seeds an empty/untrained learner and a zero-valued profile marked incomplete. It does not invent prior history. The production profile learner reads seven complete local days of aligned HA Recorder hourly power means from the configured load, AC and optional EV power sources. A valid complete prior HA record may therefore qualify on the first eligible daily read; no prior App telemetry is required. Missing/invalid statistics retain the previous dated complete profile, if any. Historic means never establish live-dispatch freshness (load 120 seconds; AC 300 seconds). A validated dated Recorder import is an optional migration path; see `PROFILE_SEED.example.json` and the profile section in `OPERATIONS.md`. No prior helper entities are required for a clean installation.

## Installation scope

The package declares amd64, Python 3.12 slim pinned in `Dockerfile`, Home Assistant API enabled, Supervisor API disabled, ingress enabled on internal port 8099, host networking disabled, manual boot, and no fixed host port. Persistent state is under the App’s `/data` directory, including `/data/tyn.sqlite3`. No RAM or storage sizing minimum is established in the release metadata; retain ordinary HA backups and monitor available storage.

## Optional one-time dated Recorder profile import

A clean install may leave `profile_seed` as `{}`; it derives the basic load profile from qualified historical HA Recorder means. If upgrading an existing App whose previously verified 24-hour helper profile has no date/completeness metadata in App storage, an operator can supply one private `profile_seed` in **Configuration**. This seed is imported once; normal profile maintenance uses a bounded daily HA Recorder read (with a retry after a genuine reconnect if the prior read failed), not repeated polling of the entire history.

The seed uses Australia/Sydney local midnights and must contain exactly the schema shown in `PROFILE_SEED.example.json`: `schema` = `tyn.load-profile.v1`; `window_start` and `window_end` as offset-bearing ISO datetimes at local midnight exactly seven Sydney calendar days apart; `completed_at` as the actual Recorder automation completion timestamp; `hourly_mean_kw` as the exact 24 hourly base means in kW; and `evidence` with `source` = `recorder.get_statistics`, `hourly_records` = `168`, `complete` and `aligned` = `true`, the actual automation `trace_ref`, `statistic_ids` keyed as `home_ex_ev` and `ac`, and formula `max(0, home_ex_ev_mean_kw - max(0, ac_mean_kw - 0.012))`. The completion timestamp must not be future-dated or more than eight days old when first applied. The code validates the schema, seven Sydney calendar-day boundaries, completion age, 24 finite 0–20 kW values, evidence fields, and one-time digest. A DST transition can make the seven-day UTC interval 167 or 169 hours while the seed still requires 168 records; such a seed is not accepted. Do not invent or pad an hour. It cannot independently prove an external Recorder trace, so the supplied `trace_ref` and statistic IDs must point to the actual complete automation run.

Use the exact 24 helper means only when the existing Recorder automation trace proves a complete aligned seven-day window and the helper values equal that trace’s result. Convert stored W values to kW without rounding beyond the existing profile precision. Paste the object in `profile_seed`; leave all other migrated options alone. On first valid application, TYN atomically writes only `profile_kw`, `profile_window_end`, `profile_as_of`, and a digest/provenance receipt to its own `/data` state. Existing policy preferences, adaptive state, EV settings and current session fields are retained. Restart with the same field is idempotent; a different second seed or a seed replacing an already dated profile is rejected. After the receipt is confirmed in the App log/dashboard and the profile is marked complete, clear `profile_seed` back to `{}` in Configuration; the stored receipt and profile remain. Invalid, partial, misaligned, stale, future, or non-finite seeds do not silently fall back to a sample profile.



## Upgrade from a preceding release

Upgrade using the normal Supervisor App update workflow after backing up app-owned data. Existing option values, EV plans, calibration, learned profiles, and other saved settings remain in the app configuration and `/data` state. The editable curtailment threshold defaults to $0.01/kWh for older settings records and is saved through the dashboard Settings draft/apply workflow. The optional native EV meter bindings are not inserted automatically into an existing `native_bindings` object; configure `ev_power` and `ev_energy` together only when established upstream meter entities are available. Existing external EV meter/session/notification automations remain independently owned. `soc_liveness` is also optional and is not added automatically. First-run and restart ARM intent remains durable; saved ARM is re-evaluated through SAFE and current authority checks rather than replaying an old command.

Seven new recurring EV forecast rows are prefilled at 21:00 Sydney local for two hours but are all disabled, including on upgrade. A user must enable the desired days, stage the schedule and Apply it. Disabling a day preserves its saved time and duration. Existing one-off plans, calibration and learned profiles are retained. No charger commands, new entity bindings or re-commissioning are introduced by this preference.

Version 1.1.2 introduces no new required entity bindings or commissioning step. The existing optional persistent-fault reminder interval defaults to 30 minutes for existing installs. Existing ownership and restart authority checks remain in place. Confirm the configured source sensors have Recorder history and hourly power statistics; an App restart does not require re-seeding a valid prior profile.
