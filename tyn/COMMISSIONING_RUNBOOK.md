# Commissioning, operation handover, and rollback — Version 1.1.2

This runbook describes a human-approved ownership transfer. Installing or starting the App does not authorize control. Do not operate two writers in parallel.

## Sigenergy compatibility and actuator mapping

The executor uses Sigenergy-specific EMS options; no other inverter brand is supported or claimed compatible. Review the [Sigenergy actuator contract](BINDINGS.md#sigenergy-actuator-contract) for the exact mode strings, six control aliases and source validation ceilings. For a different Sigenergy installation, map existing entity IDs and verify the installed equipment's limits, unit, option and readback semantics. Do not infer compatibility from similar names; if the contract differs, remain observe-only and require source adaptation and validation before commissioning.

## Observe-only preparation

1. Make and verify a restorable Home Assistant backup. Record current controller, plant settings, mode, limits, reserve, and actual readbacks.
2. Install TYN stopped. Use `app_mode: observe_only`, handover false, all six control aliases absent (`{}`), and the complete required native bindings. Leave legacy bindings `{}` for a clean start.
3. Start manually in observe-only. Check App logs and dashboard inputs. Confirm no select/number write service calls occur. Existing controller remains sole writer.
4. Resolve missing or stale inputs upstream. Confirm coherent Amber intervals, Solcast forecast coverage, physical plant state, and seven-day profile readiness where required.

## Single-owner handover

1. Inventory every automation, script, App, or external process that can write mode, export, PCS, charge, discharge, or backup reserve.
2. Agree on a maintenance window and ensure the backup can be restored.
3. Stop the old controller. Verify it no longer owns authority or issues writes; resolve retained intents and scheduled automations. Do not infer this from a stopped UI alone.
4. Validate the six commissioning aliases against actual device domains, units, options, limits, and readbacks. Configure a native EV power and cumulative-energy pair only when an established meter is available. `ev_reporting_enabled` is retained for config compatibility and does not publish a TYN EV sensor; keep EV start/stop notifications with their independent owner. Health and overrun notifications have their separate `health_notifications_enabled` option and configured notification target.
5. Only after the owner explicitly confirms sole ownership transfer, set commissioning mode and `ownership_handover_verified: true`, then restart.
6. Verify TYN reaches SAFE from actual device readbacks and remains disarmed. A dashboard state or command acknowledgement is not enough.
7. Resolve any failed or unavailable readback. The owner may then separately arm through authenticated admin ingress and confirm actual readbacks and stable operation. Configure both optional native EV meter bindings only when the existing upstream power and cumulative-energy entities are verified. Preserve the independent meter and its statistic identity. Keep native EV start/stop notifications with their independent owner. The `health_notifications_enabled` option separately controls TYN health transitions and planned-EV overrun warnings through the configured `notify_service`.

ARM intent is distinct from the temporary executor state SAFE. With operator
ARM retained, manual profiles can be selected even when economic inputs are
invalid or unaccepted. The serial executor still applies physical authority,
ownership, equipment, grid, SOC reserve, and device-limit protections; manual
selection is not a bypass. Standby, charge and export expire after ten
minutes; self-consume remains selected until changed. Automatic returns to
controller decisions.

If the owner has not confirmed the transfer, remain observe-only and disarmed.

## Disarm and rollback

1. Request Release/SAFE using the authenticated app control.
2. Confirm actual device readbacks match SAFE. If not, stop and investigate using the device’s own controls and protection procedures.
3. After final SAFE is verified, TYN relinquishes actuation and enters observer operation. Confirm actual final readbacks, then verify that the actuator executor and independent heartbeat are inactive while forecasts, advisory Vo/Va and data collection continue. Later external changes must not trigger SAFE reassertion after release; a cached readback is not a fresh device reading. For a rollback or actual process shutdown, stop TYN using the native Home Assistant App Stop feature. Keep other writers stopped until ownership is clear.
4. Preserve TYN data and the HA backup. Restore the previous package/configuration only after confirming a single intended writer.
5. Re-enable a prior controller only as a separate reviewed transition. Never start it while TYN remains authoritative.

## Removal

Version 1.1.2 has no TYN MQTT publisher and performs no broker cleanup. Historical Version 1.0.0 source review found one retained power discovery topic, `homeassistant/sensor/tyn_ev_power/config`, and non-retained `tyn/ev/state` power messages; it did not find a TYN EV energy discovery topic. If an older install enabled that publisher, first inspect whether anything consumes its TYN power entity and move that consumer to its independent native meter. Only then, as a separate operator-approved migration, clear that exact retained TYN power discovery and verify its removal. Do not delete a pre-existing HA Energy Integration entity, its statistic identity, Recorder history, or the independently owned native EV meter/session/notification automation. Do not clear any broker topic on the assumption that Version 1.1.2 will do it automatically.

App policy and learned state live under TYN’s `/data` directory. Back up before removal. Remove only TYN-owned data through the supported Supervisor administrator workflow. Do not remove other apps’ data.

## Limits

This procedure is not a substitute for device documentation or physical protection. Actual HAOS/Supervisor lifecycle behavior, device readbacks, watchdog behavior, restore, and site cutover require target-site confirmation. Do not infer general hardware or economic qualification from one installation.
