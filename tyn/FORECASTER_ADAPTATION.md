# Forecaster adaptation for your household — Version 1.1.2

TYN is an **as-is, operator-configured reference implementation**, not plug-and-play energy software. It has no support commitment, promised updates, or compatibility guarantee. Functionality beyond an example installation is unvalidated. This guide explains how a technically capable user can study and adapt the forecast model for their own installation; it does not certify that adaptation as safe or accurate.

TYN’s product goal is to automate electricity buying and selling around household priorities. It combines a historically learned basic household profile with forward-looking planned EV charging, weather-informed AC expectations and detected elevated appliance use. This separates routine demand from significant intermittent loads rather than assuming the same activities recur from day to day. These forecasts inform battery decisions; they do not issue commands to an EV charger or AC appliance. The App’s separate inverter control path is protected by independent ownership, authority, executor, heartbeat, SAFE and readback checks. Do not weaken or bypass those checks to make a forecast fit.

## Read the implementation first

This guide describes the forecast model used by TYN Version 1.1.2. Review any differences against the exact source you run. Use these files as the source of truth:

- [`forecaster.py`](forecaster.py): `ForecastSettings`, `ForecastInputs`, pure `Forecast`, PV and load composition, `tyn.forecast.v1` output.
- [`migration.py`](migration.py): seven-day profile compilation, BOM weather assessment, evening AC intervals, EV session estimate, validated profile seed, PV learning qualification.
- [`elevated.py`](elevated.py): complete-bucket elevated appliance detection and forecast overlay.
- [`host.py`](host.py): native HA entity composition and input-quality checks.
- [`runtime.py`](runtime.py): profile collection, learning lifecycle, planned EV load, AC forecast updates.
- [`ha_app.py`](ha_app.py): App options and fresh-install state.
- [`dashboard.py`](dashboard.py): staged AC/EV/PV settings and validated application.
- [`config.yaml`](config.yaml): install-time configuration schema. It does **not** expose every forecaster constant.
- Tests: [`test_forecast_provider.py`](test_forecast_provider.py), [`test_elevated.py`](test_elevated.py), [`test_input_quality.py`](test_input_quality.py), [`test_native_qualification.py`](test_native_qualification.py), and [`test_observe_preview_and_transactions.py`](test_observe_preview_and_transactions.py).

Before adapting, compare the source version you actually forked with these paths. A later release may have different logic or settings.

## Base household load

The intended base profile is 24 hourly means in kW, indexed by the configured local time. It represents household load with EV and AC overlays excluded, so those layers can be added once rather than counted twice.

The production Recorder profile learner requests the configured total-load, AC and optional EV power hourly means from Home Assistant Recorder in kW, using the seven local days ending at Sydney midnight. It derives `home_ex_ev` from measured total load minus measured EV power, bounded below by zero. If no EV pair is configured the full measured total load is retained; an unmetered EV cannot be separately identified. A configured but missing/invalid EV series rejects the incomplete read. `Runtime.profile` consumes the staged 24-hour result from the off-lock worker using the existing `migration.compile_base` calculation. For each hour it computes:

```text
max(0, home_ex_ev_mean_kw - max(0, ac_mean_kw - 0.012))
```

The 0.012 kW subtraction is a 12 W boundary adjustment present in the implementation. The live compiler requires aligned statistics for the full seven-local-day window (167, 168 or 169 elapsed UTC hours) and at least six samples per local hour bucket. A fresh Home Assistant App state starts with 24 zero values and profile completeness 0; those zeros are an **untrained placeholder**, not a claim that the household uses no power.

Forecast metadata calls a profile qualified after at least seven complete days and while the profile timestamp is no more than eight days old. Learning-quality flags are separate from plant authority and safety gates.

The optional `profile_seed` path is not ordinary tuning. It requires the documented schema, 24 hourly means, exactly 168 aligned Recorder records, statistic IDs and a real trace reference; the App validates the supplied metadata but cannot prove that an external trace is authentic. Its bounds are 0–20 kW per hour and a completion timestamp no more than eight days old. The window must span exactly seven Australia/Sydney local calendar days, with Sydney-local-midnight boundaries. A DST transition can make that window 167 or 169 elapsed UTC hours while the seed format still requires 168 records; the importer rejects incomplete or misaligned coverage. Do not fabricate or pad hours to force acceptance.

**Model limit:** the base profile is one average per hour, not a weekday/weekend, seasonal, occupancy, or tariff-aware model. Existing elevated appliance and explicit EV/AC overlays provide other behavior. Do not claim the model learns every household schedule.

## AC forecast and climate assumptions

The source expects AC power in kW and weather as hourly temperature in °C and humidity in percent RH. The binding contract and upstream HA source must use those semantics. App UI, local schedule parsing, AC assessment-day handling, manual same-day flags and profile-seed day boundaries use Australia/Sydney. `ForecastSettings.timezone_name` defaults to Australia/Sydney and is a source-level customization, not an install-time option. The dashboard also has Sydney-specific presentation and migration code; changing that one setting alone does not convert the App to another region.

The implementation combines observed AC phase, owner heat/cool/sustain expectations, optional schedule rules, weather assessment, and manual overrides:

- Default `ForecastSettings` values include a 07:30 local hard cutoff, 3 kW AC cap, 1.5-hour cooling allowance, 2.5 kW sustain cap, and no explicit `ac_schedule_rules`.
- Settings exposes the staged morning AC cutoff, which defaults to 07:30. Enter the time AC typically switches off in the morning, whether automatic or manual; blank defaults to 07:30. This informs the weather forecast and does not command the AC. The EV & AC view preserves the automatic weather assessment and today-only overrides. The legacy optional AC schedule schema remains for compatibility with saved configuration; the 1.1.2 dashboard does not create new weekly AC schedules or erase previously saved rules.
- The evening assessor in `migration.py` looks at BOM hourly conditions. Heating qualification uses a sufficiently covered forecast from around 23:00 through 07:30 and a minimum temperature at or below 9°C. Cooling considers temperature/RH in the local afternoon/evening window: at least 27°C, or at least 24°C with calculated dew point at least 17°C.
- Generated heating/cooling intervals use source constants (including 1.1/2.0 kW early segments and 0.7/1.0 kW later segments) and remain bounded by the forecaster cap and the hard cutoff. The forecast test records the expected 07:30 cutoff.
- Manual heat/cool expectations and AC schedules affect the forecast. Temporary overrides have explicit expiry and do not remove the hard cutoff. The established AC assessment day is 09:00 Sydney time to the following 09:00.

These constants are embedded in code and reflect an inherited model, not a universal HVAC profile. A different climate, heat-pump duty cycle, thermostat behavior, or AC electrical draw may warrant changing the model. Compare predicted intervals with measured AC data before proposing changes. Do not infer appliance-control capability from an AC forecast.

## Elevated appliance forecast

`elevated.py` consumes aligned five-minute buckets: household power excluding EV, AC power, and EV min/max power, in W. A missing bucket is not filled. EV start/stop transition buckets are excluded as appliance evidence.

The source detects an elevated appliance event from 500 W excess in one bucket or 350 W excess in two consecutive buckets. It tracks an approximately 1.7 kWh, two-hour forecast budget, uses a 70/30 recent-power smoothing step, and clears after eight quiet buckets (each at or below 200 W). The forecast overlay is capped at 3 kW. These are implementation thresholds inherited from the prior automation, not editable `config.yaml` settings and not proven for every appliance mix.

The household learning input is decomposed from total measured site load using the configured paired native EV meter when available. If no pair is configured, ordinary household learning continues without inferring EV power from total load minus AC. Total measured site load already includes EV and is decomposed once.

## EV forecast and conversion assumptions

The App has a staged EV plan form with planning method (start and target EV SoC or duration), scheduled Sydney-local start time, EV SoC values, and duration. Fresh-install preferences include 20% start SOC, 80% target SOC, 3 hours duration, and 1.25 kWh per SOC percentage point. These are defaults, not observations or universal battery characteristics.

EV plan power continues to use the existing charger-current, calibration-factor, and SOC/duration settings. When live metering is configured, actual session power and energy come from native HA inputs; the planning calibration does not synthesize a second live meter.

Actual EV session power and energy come from the optional paired native EV meter: instantaneous charger/circuit power (W or kW) and cumulative energy (Wh or kWh). Session energy is a cumulative-meter delta; genuine zero and unavailable remain distinct, and a reset or gap is not converted into energy. The meter pair is optional in the schema for EV-free setups, but both readings are required for actual EV session reporting. If only power is natively exposed, an existing independently owned HA cumulative-energy meter may be used after its source, unit and cumulative semantics are verified; TYN does not estimate actual session energy. The native EV measurement path has no ongoing load-minus-AC session detector or duplicate TYN EV meter. A one-time legacy saved-session handover check may use the stored session baseline during migration; it is not the native meter source or a continuing detector fallback. The configured paired meter remains authoritative for live native measurements. The active measured session and committed forecast plan are combined by maximum, not added twice.

Adapt charger current, measured voltage assumptions, conversion factor, battery energy-per-SOC, start/target SOC, duration, and schedule to the actual charger/vehicle and measurement boundary. Do not treat the EV plan as a charger command. Version 1.1.2 has no TYN EV power sensor publisher.

### Recurring EV forecast

The seven app-owned weekly rows contain an ISO weekday abbreviation (`mon` … `sun`), boolean `enabled`, Sydney-local `start_local` (`HH:mm` at a 15-minute boundary), and elapsed `duration_hours` (0.5–24 hours in half-hour increments). Defaults are disabled, 21:00 and two hours. Stage and Apply persist all seven together; disabling a row retains its time and duration. The forecast expands only relevant occurrences in covered source intervals, including cross-midnight and week boundaries. Ambiguous or nonexistent DST starts are omitted with diagnostics rather than shifted or guessed; an unresolved obligation cannot qualify a stored-energy fallback sale. A committed one-off forecast supersedes any overlapping recurring occurrence, including its non-overlapping tail. Concurrent overlapping recurrent intervals describe one charger, not additive power. Live native power and a planned load use their maximum, not their sum. Recurring power uses the same calibrated charger estimate and ceiling as the one-off, while the already committed one-off retains its booked power. No recurrence creates a physical EV session, command or additional meter.

## PV forecast and correction layers

The `tyn.forecast.v1` provider treats the PV boundary as **NET_AC**. The legacy wire key `pv_dc_kw` is still emitted with net AC kW semantics; do not apply a second DC-to-AC conversion. Solcast source points are timestamped and use the configured estimate field. The provider builds its physical horizon from source validity and timestamped points; it does not invent missing intervals or extend the horizon to a fixed 30 hours.

The PV forecast layer is:

```text
raw Solcast `estimate` forecast
× site horizon shade factor
× valid upstream cloud factor (clamped 0..1)
× (1 - qualified adaptive reduction)
× valid physical calibration factor
```

- A physical calibration factor is applied only when finite, greater than 0 and at most 1.5, and dated within 30 days; otherwise the neutral factor 1.0 is used.
- The built-in shade horizon has azimuth points 255° through 345° and corresponding altitude values in `ForecastSettings`. Shade geometry uses `zone.home` latitude/longitude. If shading is enabled but coordinates are missing/invalid, the learner is not qualified. A cold start that misses `zone.home` rechecks it once during a fresh input connection, off the control path; previously validated geometry is retained on ordinary reconnects. If metadata remains unavailable, the raw forecast remains visible and shading is unqualified. Those horizon points are inherited starting values, not a universal roof or tree-line survey.
- Fresh-install persisted local choices set shading and adaptive correction false, even though standalone `ForecastSettings` constructor defaults are true. Check the App’s persisted settings rather than assuming the pure-class defaults describe a fresh HA App.
- Adaptive correction requires enabled/qualified state, matching Solcast issue vintage and shade setting, a same-local-day observation, valid generation freshness (420 seconds), and reduction within 0–70%. The learner consumes qualified five-minute PV/SOC evidence. The source tests cover three consecutive deficits before initial correction, decay cases, and stale-state rejection. Following an input reconnect or App start, a bounded read of up to two hours of settled HA Recorder states reconstructs eligible five-minute bins for the current local day, including original scalar Solcast forecast and issue timestamps, PV, SOC, and plant-state evidence. Unknown/unavailable series, an issue revision inside a bin, or potentially curtailed high SOC without sufficient evidence reject that bin. A revision between independently qualified bins does not erase the correction. No newer qualified live checkpoint is overwritten. A prior correction is not re-dated to manufacture freshness; valid matching issue and generation remain required. The ordinary live learner still aggregates its own mirrored native observations. The HA Recorder replay takes place off the control path and cannot issue physical commands. It is not a generic cloud predictor.
- Cloud attenuation is used only when supplied as a valid upstream factor; the model does not derive it from guessed weather.

Adapt site geometry, shade horizon and the calibration boundary only after comparing timestamp-aligned Solcast forecast with actual net AC PV. A valid model correction must not hide a stale/missing PV input or change the source’s NET_AC contract.

## What can be changed, and where

| Adaptation | Actual entry point | Status |
|---|---|---|
| Entity IDs, source integration and units | `config.yaml` → `native_bindings`, documented in `BINDINGS.md` | Install-time mapping; required roles must remain complete and semantically valid. |
| Basic 24-hour load profile | Runtime Recorder learner or validated `profile_seed` | Learned/seeded values; not a free-form config option. |
| EV timing and target plan | Dashboard EV plan stage/commit | Forecast plan, not an appliance command. |
| EV charger A, factor, kWh/SOC | Dashboard settings draft (`dashboard.py`) | Validated and committed explicitly, also while armed. |
| AC morning cutoff | Dashboard Settings draft | Validated and committed explicitly, also while armed; blank defaults to 07:30. Legacy AC schedule rules are retained, not editable through this view. |
| Weekly EV forecast | EV & AC staged `ev_schedule_rules` | Seven days, enabled individually, persisted only on Apply; forecast only. |
| Shading/adaptive toggles | Dashboard forecast options draft | Validated and persisted. |
| Model constants, weather thresholds, horizon points, detector behavior | `forecaster.py`, `migration.py`, `elevated.py` in a user fork | Source change; requires code review, focused tests, and installation validation. |
| Vo/Va semantics and output contract | `forecaster.py`, bridge/engine consumers | Preserve contract; model tuning is not permission to rewrite safety or decision gates. |

`config.yaml` exposes `app_mode`, ownership handover, bindings, profile seed and notification options. The legacy `ev_reporting_enabled` option remains accepted for configuration compatibility but no longer publishes MQTT. It does not expose the forecast constants above. Do not invent config keys or edit a live installation’s code to emulate them.

## Forecast contract consumed by Vo/Va

A forecast adaptation must preserve valid `tyn.forecast.v1` data:

- Each slot has a real UTC timestamp, positive duration, `pv_dc_kw` (legacy field name, **NET_AC kW**), `load_ac_kw` (AC kW), and `reserve_soc` as a 0–1 fraction.
- Measurement SOC is a 0–1 fraction; timestamps are real observations, not a forecast or a renewed timestamp.
- Forecast intervals and price coverage keep source timestamps and durations. Missing values remain unavailable.
- Vo consumes the physical forecast. Va overlays confirmed same-slot market inputs and may decline an opportunity. The forecaster does not own plant authority, arm, executor state, heartbeat or actuator readback.

Q1–Q4 are physical/value inputs to the existing Vo/Va contract, not new
forecast inputs: Q4 is a subset of Q2 based on chronological P50 PV, timestamped
total load, the reserve glide, plant limits, and any committed EV load. With
an effective EV plan, including recurring occurrences overlapping the next PV period, recovery to the dynamic normal sell cutoff plus five percentage points is assessed after the last applicable interval ends. A fully covered but physically
unreachable target resolves to zero Q4; incomplete forecast coverage remains
unavailable. Va keeps Q2−Q4 conditional on actual forecast grid-to-load
replacement obligations and price coverage. Do not treat the target as a
new discharge floor during planned EV load or add a separate solar derating.

Do not make forecast output appear healthy by weakening input-quality checks or supplying fake zeroes, timestamps, PV points, or price confirmation. Preserve `executor.py`, `heartbeat.py`, independent authority/SAFE checks, and control/readback gates.

## AI handoff checklist

Before asking an AI assistant to inspect a fork:

1. Record the exact source commit/version and the forecast functions/settings you intend to review.
2. Keep entity IDs, credentials, hostnames, serials, meter data, occupancy details, and raw household telemetry out of the prompt. If you choose to use your own data locally, aggregate and sanitize it first.
3. Provide only the units, anonymized hourly/interval aggregates, forecast-vs-actual error summaries, and relevant source code/settings needed for the question.
4. Separate training data from a later held-out validation period. Align forecast and actual by timestamps and boundaries; report missing/stale coverage rather than filling it.
5. Ask for a diagnosis and proposed parameter changes with evidence and trade-offs. Do not ask it to change authority, executor, heartbeat, safety limits, or control behavior.
6. Apply no forecast change until a human reviews it. Keep a copy of the original model/settings.
7. Run relevant offline tests, then install the fork in observe-only mode on your own HA installation. Compare actual-vs-forecast by local hour, day, season/weather, and relevant EV/AC plans. Keep a change only when it improves held-out behavior without hiding quality failures.
8. Remain observe-only and disarmed through validation. Commissioning is a separate owner-approved one-writer handover, never a consequence of better forecast scores.

### Reusable prompt

> Review this TYN Power Controller fork at commit `<commit>`. I am considering forecast-only adaptation for my own Home Assistant installation. Do not use or request credentials, actual entity IDs, household-identifying data, or raw telemetry. Do not modify runtime code, the Vo/Va contract, executor, heartbeat, authority, SAFE, arm, or device-control paths.
>
> Use only the anonymized source/settings and timestamp-aligned aggregate forecast-vs-actual summaries I provide. First map the current model: base-load boundary and training, AC/weather assumptions, elevated loads, EV plans/detection/calibration, PV source and correction layers, data-quality gates, and output contract. Cite exact module/function/test names. Separate facts from hypotheses.
>
> Identify which settings are actually configurable in this fork and which are code constants. Propose no change unless the evidence supports it. For each proposal, state the expected effect, possible regressions, required held-out period, missing-data limitations, and focused tests. Preserve the `tyn.forecast.v1` contract and all independent Vo/Va, executor, heartbeat, authority, SAFE, readback and commissioning checks. Finish with an observe-only validation plan; do not recommend arming based on forecast fit.

## Evidence and boundaries

Historical Version 1.0.5 regression evidence and current Version 1.1.2 tests are synthetic and offline. `test_ev_weekly_schedule.py` covers persisted defaults, calibration, recurring overlap/DST and Q4 qualification. `test_native_ev_meter.py` and `test_native_lifecycle.py` cover cumulative-meter session deltas, reset/unavailability handling, restart continuity and plan/load overlap. `test_forecast_provider.py` covers base/AC/EV composition, cutoff and schedule behavior, seven-day profile qualification, PV corrections and validity, and timestamp-bounded horizons. `test_elevated.py` covers event detection and complete-bucket handling. These tests are not household backtesting or general hardware qualification. Exact counts and historical candidate results remain in `RELEASE_TEST_SUMMARY.md`.

No hardware, tariff, integration, or forecast accuracy qualification is claimed here.

## Native EV measurement in Version 1.1.2

For actual EV measurement, bind `ev_power` to the normal upstream charger/circuit instantaneous power sensor and `ev_energy` to its companion cumulative-energy meter. Supply both together. If the source only exposes power, a verified cumulative kWh entity from an existing independent HA integration may serve as the companion binding; do not synthesize a TYN meter or silently estimate actual energy. With no pair, EV planning and its forecast load still work while actual EV session measurement remains unavailable. Valid unchanged power and true zero differ from unavailable input; resets and gaps remain visible. Whole-house measured load already includes EV and is decomposed once for learning. A live session and overlapping committed plan use the maximum contribution, not their sum.
