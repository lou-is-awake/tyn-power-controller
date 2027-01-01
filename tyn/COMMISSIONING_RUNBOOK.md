# Commissioning, operation handover, and rollback — Version 1.01

This runbook describes a human-approved ownership transfer. Installing or starting the App does not authorize control. Do not operate two writers in parallel.

## Observe-only preparation

1. Make and verify a restorable Home Assistant backup. Record current controller, plant settings, mode, limits, reserve, and actual readbacks.
2. Install TYN stopped. Use `app_mode: observe_only`, handover false, all six control aliases absent (`{}`), and the complete required native bindings. Leave legacy bindings `{}` for a clean start.
3. Start manually in observe-only. Check App logs and dashboard inputs. Confirm no select/number write service calls occur. Existing controller remains sole writer.
4. Resolve missing or stale inputs upstream. Confirm coherent Amber intervals, Solcast forecast coverage, physical plant state, and seven-day profile readiness where required.

## Single-owner handover

1. Inventory every automation, script, App, or external process that can write mode, export, PCS, charge, discharge, or backup reserve.
2. Agree on a maintenance window and ensure the backup can be restored.
3. Stop the old controller. Verify it no longer owns authority or issues writes; resolve retained intents and scheduled automations. Do not infer this from a stopped UI alone.
4. Validate the six commissioning aliases against actual device domains, units, options, limits, and readbacks. Keep EV reporting and notifications disabled unless separately reviewed.
5. Only after the owner explicitly confirms sole ownership transfer, set commissioning mode and `ownership_handover_verified: true`, then restart.
6. Verify TYN reaches SAFE from actual device readbacks and remains disarmed. A dashboard state or command acknowledgement is not enough.
7. Resolve any failed or unavailable readback. The owner may then separately arm through authenticated admin ingress and confirm actual readbacks and stable operation. Configure both optional native EV meter bindings only when an existing physical or synthetic HA meter is available. Preserve that meter and its statistic identity. Keep native EV start/stop notifications with their independent owner. The `health_notifications_enabled` option separately controls TYN health transitions and planned-EV overrun warnings through the configured `notify_service`.

If the owner has not confirmed the transfer, remain observe-only and disarmed.

## Disarm and rollback

1. Request Release/SAFE using the authenticated app control.
2. Confirm actual device readbacks match SAFE. If not, stop and investigate using the device’s own controls and protection procedures.
3. Stop TYN and verify SAFE persists. Keep all other writers stopped until control ownership is clear.
4. Preserve TYN data and the HA backup. Restore the previous package/configuration only after confirming a single intended writer.
5. Re-enable a prior controller only as a separate reviewed transition. Never start it while TYN remains authoritative.

## Removal

Version 1.01 no longer publishes the TYN-owned EV power sensor and does not write to MQTT to clean up earlier retained discovery. If Version 1.01 had `ev_reporting_enabled: true`, first inspect whether any existing meter consumes `sensor.tyn_ev_actual_power`; move that meter to its existing native EV power source before removing TYN discovery. Then, only as a separate operator-approved migration, publish an empty retained payload to `homeassistant/sensor/tyn_ev_power/config` and verify the TYN power entity is removed. Version 1.01 published one retained power discovery config and non-retained `tyn/ev/state` power messages; source and tests show no TYN EV energy discovery topic. Do not delete a pre-existing HA Energy Integration entity, its statistic identity, Recorder history, or the independently owned native EV meter/session/notification automation. For the documented installed Version 1.01 configuration with EV reporting false, no automatic broker cleanup is needed. No MQTT cleanup is performed by this candidate.

App policy and learned state live under TYN’s `/data` directory. Back up before removal. Remove only TYN-owned data through the supported Supervisor administrator workflow. Do not remove other apps’ data.

## Limits

This procedure is not a substitute for device documentation or physical protection. Actual HAOS/Supervisor lifecycle behavior, device readbacks, watchdog behavior, restore, and site cutover require target-site confirmation. Do not infer general hardware or economic qualification from one installation.
