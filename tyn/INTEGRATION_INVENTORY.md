# Native integration inventory — Version 1.01

## Runtime input roles

The generic `native_bindings.example.json` contains 22 required and nine optional input aliases: `ac`, `alarms`, `api`, `backup`, `battery_power`, `bom`, `buy`, `cycle_meter`, `dew`, `ems`, `ev_energy`, `ev_power`, `fallback`, `field`, `fit`, `grid`, `grid_power`, `humidity`, `load`, `poll`, `power_now`, `pv`, `remote`, `room`, `running`, `soc`, `soc_liveness`, `third`, `today`, `tomorrow`, and `voltage`. They refer to existing upstream Home Assistant entities and forecast services. No concrete entity ID is included. Missing required or unknown options are rejected before any Supervisor request; optional roles may be omitted.

No legacy helper entity is a required runtime binding. The `energy` value used internally by the simulator/runtime is app-owned state, not an input alias. Upstream integration entities such as backup reserve and source freshness remain read-only inputs.

## Control boundary

The separate control map has six keys: `mode`, `export`, `pcs`, `charge`, `discharge`, and `backup`. The backup control must match the configured backup readback entity. Device-control calls pass through the Supervisor API adapter. Version 1.01 has no MQTT publisher; configured notifications call only the selected Supervisor Core notify service or notify entity. There is no direct inverter, broker, Modbus or host-network path. Dashboard ingress admits the documented standard Home Assistant Supervisor ingress peer only; forwarded headers do not establish peer identity. The panel is admin-only.

## Migration and lifecycle

First startup requires native upstream inputs only. `legacy_bindings` is `{}` by default; if an existing install is being preserved, a complete 39-key map is an optional, validated, one-time snapshot. The pair of manual AC forecast preference aliases can be included as an optional extension; active values require same-day source timestamps and never carry inverter authority. Clean startup writes established internal policy defaults, empty learned PV state and an explicitly incomplete load profile. It starts observe-only/disarmed and does not read old helpers. Restart reads the app-owned `/data` snapshot. Fallback weather, dew point, humidity and room temperature bindings are optional.

The default composition has no write gateway. Commissioning requires a separately attested ownership handover, verifies SAFE on startup, and remains disarmed until an explicit authenticated operator action. See `COMMISSIONING_RUNBOOK.md`.

## EV input and notification adapter

Live EV measurement optionally consumes a paired native HA power and cumulative energy source. Power is normalized from W/kW and energy from Wh/kWh. TYN does not derive a second EV session detector from load minus AC or integrate a duplicate internal meter. An unavailable meter is explicitly unavailable; a reset produces a gap. EV plans and forecast contributions remain available without a meter. The existing external HA EV meter/session/notification owner remains independent; configure only its existing inputs and notification ownership.

## Elevated load and retained legacy publications

Elevated-load detection remains internal and does not publish old event helpers or duplicate forecast/battery-guard topics. Existing external producers remain independently owned.

The public HA Core/Mosquitto images were pulled by immutable amd64 digest, but a Core MQTT config-flow was not completed in this offline run. MQTT discovery, expiry observed by Core, and entity-registry/statistic continuity remain open gates.


## Health warnings

Health transitions are derived from existing runtime state, stored in a bounded internal table, deduplicated, and cleared on recovery. They reuse the configured notification service; no additional entities or control gates are added. The external app-running monitor remains separate. Long-term diagnostic history retention is not part of this maintenance release.
