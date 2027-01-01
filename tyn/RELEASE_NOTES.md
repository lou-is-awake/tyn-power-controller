# TYN Power Controller — Version 1.03

Adds optional native gateway liveness qualification for a valid held SOC; unchanged battery power no longer causes an unnecessary expiry when the configured gateway communication metric is current. No change to VoVa economics or dispatch mode.

# TYN Power Controller — Version 1.02

Compatibility hotfix to Version 1.01 (Supervisor 1.0.2): loading saved Version 1.00 settings now ignores the two obsolete EV detector-only preferences, without discarding other settings or history.

# TYN Power Controller — Version 1.01

Maintenance release based on public GitHub commit `76766d7ef9b80f45bd2fa534fecc41ce6e0fc9a0`.

- EV live measurement uses the configured native HA power and cumulative energy pair. Power accepts W/kW, energy accepts Wh/kWh. No duplicate detector or internal EV energy integration remains in the native measurement path.
- Valid unchanged states and genuine zero are preserved; unavailable values and meter resets remain unavailable/gaps. Restart restores the native EV session baseline from app-owned state.
- EV planning, SOC/duration calibration, committed future load, AC forecasts, and household forecasts remain. Measured total load is decomposed once, and live/planned EV contributions overlap without double counting. Meter bindings remain optional for upgrade compatibility.
- Health warnings are deduplicated and cleared on recovery from existing runtime state. They reuse configured notifications, add no control gates or HA entities, and do not replace the separate external app-running monitor.
- `notify_target_kind: entity` preserves v1.00 behavior through `notify.send_message`; set it to `service` for a legacy `notify.*` service alias. The service call is restricted to that configured notify alias and sends only title/message.
- GPL-3.0-only is retained. No backend history-retention redesign or unrelated dashboard/economic/control change is included.

No production Home Assistant changes, installs, live commissioning, or GitHub writes were performed.
