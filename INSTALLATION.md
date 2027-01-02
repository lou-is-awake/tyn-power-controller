# Installation prerequisites — Version 1.1.1

TYN is an operator-configured Home Assistant App. Before installing, check whether Home Assistant already exposes the required data and, if you intend to commission control, the matching Sigenergy EMS controls. TYN maps existing entities; it does not install or replace the upstream integrations. The executor is Sigenergy-specific and does not claim compatibility with another inverter brand.

## 1. Requisite inputs

| Source | Default integration used by the reference installation | Required data in Home Assistant |
|---|---|---|
| Inverter/ESS telemetry and control (plant Modbus integration) | [sigenergy2mqtt](https://github.com/seud0nym/sigenergy2mqtt) | Battery SOC, actual PV generation and household power, separately metered AC power, plant/grid state, alarms, EMS authority/mode, backup reserve, cycle energy and voltage. Grid and battery power are additional role-specific observations where available. |
| Electricity import/export pricing | [Amber Express](https://github.com/hass-energy/amber-express) | Current confirmed import and feed-in prices with matching interval attributes, and price forecast coverage as needed by Va. Estimates alone cannot authorize economic decisions. |
| Solar PV generation forecast | [Solcast PV Forecast](https://github.com/BJReplay/ha-solcast-solar) | Required PV forecast entities, timestamped numeric forecast arrays, issue time and selected `estimate` field. |
| Weather observations and forecast | [Bureau of Meteorology](https://github.com/bremor/bureau_of_meteorology) | Existing weather entity with current temperature and compatible hourly forecast data used by the forecaster. |
| Dedicated EV circuit power and cumulative energy (optional) | Existing native metering; reference HA entities use [Template](https://github.com/home-assistant/core/tree/dev/homeassistant/components/template) and [Integral](https://github.com/home-assistant/core/tree/dev/homeassistant/components/integration) integrations | Independently established instantaneous EV power and cumulative energy, provided as a compatible pair. This is site-specific rather than a mandatory additional integration. Never infer measured EV power from total home load minus AC. |

The source names describe the data needed, not an assertion that any integration with a similar name is compatible. Default integrations are the projects used in the reference installation; alternative sources require equivalent valid entity semantics and validation against the bindings contract. Control remains specific to Sigenergy EMS. The household and AC observations can come from the same inverter/controller Modbus integration via its metering channels. Home Assistant's built-in Recorder must retain seven complete aligned local days of qualified hourly power statistics for a complete learned load profile.

[**Check the complete 31-role binding contract (22 required, nine optional).**](tyn/BINDINGS.md#native-input-roles-31-total-22-required-9-optional)

Optional native EV instantaneous power and cumulative energy must be mapped as a pair if actual EV session reporting is required; ordinary EV planning can operate without that pair. Optional room, humidity, dew-point, fallback weather, grid-power and SOC-liveness evidence are described in the same bindings reference. A missing optional input must remain missing, not be replaced by a fabricated sensor.

### Household load and separately metered loads

The single total household power meter is authoritative and includes the AC and EV consumption within its metering boundary. For the basic-load profile, Version 1.1.1 subtracts the measured EV load when the optional meter pair is supplied and subtracts measured AC load above the model's 12 W standby allowance. It then represents separately forecast AC and EV loads as additions to the basic-load profile. The measured household total itself is never changed. Without the EV meter pair, historical EV consumption remains part of the total-home-derived profile; manual EV forecasting is still available in 1.1.1. A configured but unavailable meter is not treated as zero.

Recurring EV forecasts are optional and are forecast-only. They start disabled and use existing calibration settings, not extra charger bindings. A separate native EV meter pair remains necessary for independently measured EV power and energy; the forecast is not proof that the charger is running.

**Current limitation:** Version 1.1.1 requires a separate AC meter to build the profile. Operating without standalone AC metering is not yet supported. Separate AC/EV optimisation should ultimately be optional; do not mistake the intended design for current functionality or supply a guessed zero-power entity just to satisfy a required binding.

## 2. Do you intend to control the Sigenergy EMS?

If not, install in observe-only mode with empty control bindings and no ownership handover. This is the default for first start.

If yes, identify the six existing control entities: native EMS mode selector; export, PCS, charge and discharge limits; and backup reserve. The exact Sigenergy mode strings, units, code validation ceilings and actual installed-system limit checks are in the [Sigenergy actuator contract](tyn/BINDINGS.md#sigenergy-actuator-contract). Entity IDs are configurable; the EMS semantics are not interchangeable. If any required binding or readback is unknown or mismatched, do not commission.

Use [AI-assisted setup](tyn/AI_INSTALL.md) if you want help reviewing the existing Sigenergy Modbus integration and other Home Assistant entities. It is read-only mapping assistance, not permission to change anything or grant authority.

## 3. Ready to install?

- Confirm required data roles can be mapped from real entities. No legacy helper set is required for a clean install.
- Check the App's platform requirements, configuration options and standard first-start steps in [SETUP_GUIDE.md](tyn/SETUP_GUIDE.md).
- Back up Home Assistant and preserve the existing controller as sole writer. Install and first start **observe-only**, with verified native bindings and empty control and legacy maps.
- Only after actual inputs and readbacks are verified, follow the [commissioning runbook](tyn/COMMISSIONING_RUNBOOK.md) for the separately approved transfer of control.

Do not use a successful install, a matching entity name or a model prediction as evidence that control is safe. If the requisite upstream data is missing, resolve it at the existing source before continuing.
