# Native integration inventory — 1.0.0-beta.3 development candidate

## Runtime input roles

The generic `native_bindings.example.json` contains 22 required and five optional input aliases: `ac`, `alarms`, `api`, `backup`, `battery_power`, `bom`, `buy`, `cycle_meter`, `dew`, `ems`, `fallback`, `field`, `fit`, `grid`, `humidity`, `load`, `poll`, `power_now`, `pv`, `remote`, `room`, `running`, `soc`, `third`, `today`, `tomorrow`, and `voltage`. They refer to existing upstream Home Assistant entities and forecast services. No concrete entity ID is included. Missing required or unknown options are rejected before any Supervisor request; optional roles may be omitted.

No legacy helper entity is a required runtime binding. The `energy` value used internally by the simulator/runtime is app-owned state, not an input alias. Upstream integration entities such as backup reserve and source freshness remain read-only inputs.

## Control boundary

The separate control map has six keys: `mode`, `export`, `pcs`, `charge`, `discharge`, and `backup`. The backup control must match the configured backup readback entity. Device-control calls pass through the Supervisor API adapter. EV reporting and notifications can call only fixed Supervisor Core services (`mqtt.publish`, `notify.send_message`) and are opt-in. There is no direct inverter, broker, Modbus or host-network path. Dashboard ingress admits actual Supervisor peer traffic only (`172.30.32.2`); forwarded headers do not establish peer identity. The panel is admin-only.

## Migration and lifecycle

First startup requires native upstream inputs only. `legacy_bindings` is `{}` by default; if an existing install is being preserved, a complete 39-key map is an optional, validated, one-time snapshot. The pair of manual AC forecast preference aliases can be included as an optional extension; active values require same-day source timestamps and never carry inverter authority. Clean startup writes established internal policy defaults, empty learned PV state and an explicitly incomplete load profile. It starts observe-only/disarmed and does not read old helpers. Restart reads the app-owned `/data` snapshot. Fallback weather, dew point, humidity and room temperature bindings are optional.

The default composition has no write gateway. Commissioning requires a separately attested ownership handover, verifies SAFE on startup, and remains disarmed until an explicit authenticated operator action. See `COMMISSIONING_RUNBOOK.md`.

## EV output and notification adapter

`native.Ingest.publish_ev` publishes an app-owned power sensor over Supervisor `mqtt.publish`, never by connecting to the broker. Activity uses the established load-minus-AC 5.5 kW / 60 second detector. Reported power uses migrated charger current × calibration factor × voltage, with the existing 240 V fallback when voltage is unavailable or outside its accepted freshness/range. The feed ceases publishing when its required source roles are stale and expires after 35 seconds. There is no dedicated EV power meter among required roles, so validation against an actual charger/meter is a commissioning blocker.

The existing HA Integration sensor is intended to stay in place, including its entity/statistic identity. Its source is changed privately to the new actual-power sensor only after isolated restore testing. That exact HA entity-registry/statistics behavior has not been verified here.

Notifications send only start, stop and overrun events to one explicitly configured `notify.*` service after `legacy_notifications_retired` is true. They are disabled by default and deduplicated durably with at-most-once semantics.

## Elevated load and retained legacy publications

The five-minute detector is internal to the app and adds its forecast interval to the existing load model. It does not publish the old event helper or any duplicate forecast/battery-guard MQTT topics. The six audited old topics remain owned by their existing producers until the separately approved legacy cutover; exact consumer roles and retirement conditions are in `LEGACY_PARITY_AUDIT.md`.

The public HA Core/Mosquitto images were pulled by immutable amd64 digest, but a Core MQTT config-flow was not completed in this offline run. MQTT discovery, expiry observed by Core, and entity-registry/statistic continuity remain open gates.
