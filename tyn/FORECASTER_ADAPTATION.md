# Forecaster adaptation for your household — Version 1.01

TYN is an **as-is, operator-configured reference implementation**, not plug-and-play energy software. It has no support commitment, promised updates, or compatibility guarantee. Functionality beyond an example installation is unvalidated. This guide explains how a technically capable user can study and adapt the forecast model for their own installation; it does not certify that adaptation as safe or accurate.

TYN’s product goal is to automate electricity buying and selling around household priorities. Its load forecast can include an owner-learned basic household profile, planned EV charging, AC expectations/schedules, and detected elevated appliance use. These plans inform forecasting. They do not necessarily issue commands to an EV charger or AC appliance. The App’s separate inverter control path is protected by independent ownership, authority, executor, heartbeat, SAFE and readback checks. Do not weaken or bypass those checks to make a forecast fit.

## Read the implementation first

This guide describes the forecast model used by TYN. Review any differences against the Version 1.01 source and tests. Use these files as the source of truth:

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

The native Recorder learner calls `Runtime.profile` and `migration.compile_base`. It uses hourly statistics named `home_ex_ev` and `ac`, both in kW, with a seven-day window ending at local midnight. For each hour it computes:

```text
max(0, home_ex_ev_mean_kw - max(0, ac_mean_kw - 0.012))
```

The 0.012 kW subtraction is a 12 W boundary adjustment present in the implementation. The live compiler requires aligned statistics for the full window and at least six samples per hour bucket. A fresh Home Assistant App state starts with 24 zero values and profile completeness 0; those zeros are an **untrained placeholder**, not a claim that the household uses no power.

Forecast metadata calls a profile qualified after at least seven complete days and while the profile timestamp is no more than eight days old. Learning-quality flags are separate from plant authority and safety gates.

The optional `profile_seed` path is not ordinary tuning. It requires the documented schema, 24 hourly means, exactly 168 aligned Recorder records, statistic IDs and a real trace reference; the app validates the supplied metadata but cannot prove that an external trace is authentic. Its bounds are 0–20 kW per hour and a completion timestamp no more than eight days old. The schema uses the configured local time zone local-midnight boundaries. Check DST-edge windows carefully: the live compiler also checks the elapsed-hour count, while the seed format requires 168 records. Do not fabricate missing hours to force acceptance.

**Model limit:** the base profile is one average per hour, not a weekday/weekend, seasonal, occupancy, or tariff-aware model. Existing elevated appliance and explicit EV/AC overlays provide other behavior. Do not claim the model learns every household schedule.

## AC forecast and climate assumptions

The source expects AC power in kW and weather as hourly temperature in °C and humidity in percent RH. The binding contract and upstream HA source must use those semantics.

The implementation combines observed AC phase, owner heat/cool/sustain expectations, optional schedule rules, weather assessment, and manual overrides:

- Default `ForecastSettings` values include a 07:30 local hard cutoff, 3 kW AC cap, 1.5-hour cooling allowance, 2.5 kW sustain cap, and no explicit `ac_schedule_rules`.
- The dashboard exposes a staged AC cutoff and a JSON schedule. A schedule contains at most 20 rules with `days`, `start_local`, `end_local`, `mode` (`heating`, `cooling`, or `sustain`), and `kw` from 0 to 3. These settings are staged, validated, and saved to App-owned settings; they are not `config.yaml` fields.
- The evening assessor in `migration.py` looks at BOM hourly conditions. Heating qualification uses a sufficiently covered forecast from around 23:00 through 07:30 and a minimum temperature at or below 9°C. Cooling considers temperature/RH in the local afternoon/evening window: at least 27°C, or at least 24°C with calculated dew point at least 17°C.
- Generated heating/cooling intervals use source constants (including 1.1/2.0 kW early segments and 0.7/1.0 kW later segments) and remain bounded by the forecaster cap and the hard cutoff. The forecast test records the expected 07:30 cutoff.
- Manual heat/cool expectations and AC schedules affect the forecast. Temporary overrides have explicit expiry and do not remove the hard cutoff. The established AC assessment day is 09:00 Sydney time to the following 09:00.

These constants are embedded in code and reflect an inherited model, not a universal HVAC profile. A different climate, heat-pump duty cycle, thermostat behavior, or AC electrical draw may warrant changing the model. Compare predicted intervals with measured AC data before proposing changes. Do not infer appliance-control capability from an AC forecast.

## Elevated appliance forecast

`elevated.py` consumes aligned five-minute buckets: household power excluding EV, AC power, and EV min/max power, in W. A missing bucket is not filled. EV start/stop transition buckets are excluded as appliance evidence.

The source detects an elevated appliance event from 500 W excess in one bucket or 350 W excess in two consecutive buckets. It tracks an approximately 1.7 kWh, two-hour forecast budget, uses a 70/30 recent-power smoothing step, and clears after eight quiet buckets (each at or below 200 W). The forecast overlay is capped at 3 kW. These are implementation thresholds inherited from the prior automation, not editable `config.yaml` settings and not proven for every appliance mix.

The household learning input is decomposed from total measured site load using the configured native EV power when available. No load-minus-AC EV detector is used in Version 1.01.

## EV forecast and conversion assumptions

The App has a staged EV plan form with planning method (`SOC` or `Duration`), scheduled Sydney-local start time, start and target SOC, and duration. Fresh-install preferences include 20% start SOC, 80% target SOC, 3 hours duration, and 1.25 kWh per SOC percentage point. These are defaults, not observations or universal battery characteristics.

EV plan power continues to use the existing charger-current, calibration-factor, and SOC/duration settings. When live metering is configured, actual session power and energy come from native HA inputs; the planning calibration does not synthesize a second live meter.

Automatic session detection subtracts fresh AC power from fresh total load and looks for residual power over 5.5 kW held for 60 seconds. Without a fresh load/AC report it does not infer a new session from a stale cached value. The active session and committed forecast plan are combined by maximum, not added twice.

Adapt charger current, measured voltage assumptions, conversion factor, battery energy-per-SOC, start/target SOC, duration, and schedule to the actual charger/vehicle and measurement boundary. Do not treat the EV plan as a charger command. Version 1.01 uses native EV meter inputs and does not publish the previous duplicate TYN EV power sensor.

## PV forecast and correction layers

The `tyn.forecast.v1` provider treats the PV boundary as **NET_AC**. The legacy wire key `pv_dc_kw` is still emitted with net AC kW semantics; do not apply a second DC-to-AC conversion. configured PV forecast provider source points are timestamped and use the configured estimate field. The provider builds its physical horizon from source validity and timestamped points; it does not invent missing intervals or extend the horizon to a fixed 30 hours.

The PV forecast layer is:

```text
raw configured PV forecast provider estimate
× site horizon shade factor
× valid upstream cloud factor (clamped 0..1)
× (1 - qualified adaptive reduction)
× valid physical calibration factor
```

- A physical calibration factor is applied only when finite, greater than 0 and at most 1.5, and dated within 30 days; otherwise the neutral factor 1.0 is used.
- The built-in shade horizon has azimuth points 255° through 345° and corresponding altitude values in `ForecastSettings`. Shade geometry uses `zone.home` latitude/longitude. If shading is enabled but coordinates are missing/invalid, the learner is not qualified. Those horizon points are inherited starting values, not a universal roof or tree-line survey.
- Fresh-install persisted local choices set shading and adaptive correction false, even though standalone `ForecastSettings` constructor defaults are true. Check the App’s persisted settings rather than assuming the pure-class defaults describe a fresh HA App.
- Adaptive correction requires enabled/qualified state, matching configured PV forecast provider issue vintage and shade setting, a same-local-day observation, valid generation freshness (420 seconds), and reduction within 0–70%. The learner consumes qualified five-minute PV/SOC evidence. The source tests cover three consecutive under-forecast points before initial correction, decay/reset cases, and stale-state rejection. It is not a generic cloud predictor.
- Cloud attenuation is used only when supplied as a valid upstream factor; the model does not derive it from guessed weather.

Adapt site geometry, shade horizon and the calibration boundary only after comparing timestamp-aligned configured PV forecast provider forecast with actual net AC PV. A valid model correction must not hide a stale/missing PV input or change the source’s NET_AC contract.

## What can be changed, and where

| Adaptation | Actual entry point | Status |
|---|---|---|
| Entity IDs, source integration and units | `config.yaml` → `native_bindings`, documented in `BINDINGS.md` | Install-time mapping; required roles must remain complete and semantically valid. |
| Basic 24-hour load profile | Runtime Recorder learner or validated `profile_seed` | Learned/seeded values; not a free-form config option. |
| EV timing and target plan | Dashboard EV plan stage/commit | Forecast plan, not an appliance command. |
| EV charger A, factor, kWh/SOC | Dashboard settings draft (`dashboard.py`) | Validated and committed explicitly, also while armed. |
| AC cutoff and schedule rules | Dashboard settings draft | Validated and committed explicitly, also while armed. Schedule schema is in `dashboard.py::_rules_parse`. |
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

Version 1.01 tests include native cumulative-meter session deltas, meter reset/unavailability handling, restart continuity, and plan/load overlap. Historic full-discovery results belong to earlier candidates, not this exact package. `test_forecast_provider.py` covers base/AC/EV composition, cutoff and schedule behavior, seven-day profile qualification, PV corrections and validity, and timestamp-bounded horizons. `test_elevated.py` covers event detection and complete-bucket handling. Those are synthetic/offline tests, not household backtesting or hardware qualification.

No hardware, tariff, integration, or forecast accuracy qualification is claimed here.

## Native EV measurement in Version 1.01

When live EV measurement is needed, configure the optional `ev_power` and `ev_energy` native bindings together. Power accepts W or kW; cumulative energy accepts Wh or kWh. TYN reads the native session power and computes session energy from the cumulative meter delta. It does not infer a second EV detector from house load minus AC. Valid unchanged values and true zero remain distinct from unavailable input. A meter reset is exposed as a gap. With no meter binding, EV plans and their forecast contribution continue to work while actual session measurement is explicitly unavailable. Whole-house measured load already includes the EV and is decomposed once for learning. A live measured session and committed plan overlap by maximum contribution, not addition.
