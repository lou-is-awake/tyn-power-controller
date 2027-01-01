# TYN Power Controller — Version 1.05

Combined candidate based on public GitHub commit `e971d2404a0aead498def1e6afc369eb439ad447`, including the preserved Version 1.04 operator ownership correction and this focused Q4 qualification update.

- Keep operator ARM intent separate from temporary executor authority. Manual profiles remain available across missing Amber pairs and rollovers until their existing expiry or a genuine physical protection; explicit DISARM retries final SAFE if needed and relinquishes future writes after verified release, including after restart.
- Qualify Q4 as a subset of Q2 using the existing chronological physical kernel. Retain the amount required to serve timestamped forecast load without avoidable grid import and reach the dynamic sell cutoff plus five percentage points after any committed planned EV charging. A complete but physically infeasible recovery resolves to zero Q4; only incomplete coverage is unavailable.
- Remove the Q4 near-dusk stage gate while retaining the existing dawn/dusk persistence evidence and Q1–Q3/Q2 economic stage behavior. A resolved Q4 governs Va even when the independent Q2 stage flag is false. Only unresolved Q4 can use the pure stored-Q2 fallback; resolved-zero Q4 uses actual conditional replacement obligations.
- Keep existing PV P50 exact, use the existing total load forecast (including committed EV, AC and auxiliary load), and preserve the Q4 sale deadline, Va price checks, sell cutoff and physical limits.
- Remove visible Q1–Q4 prefixes from the quantity summaries. Anchor SOC area shading at measured NOW and shade only forecast values to its right.
- Preserve the shared-tranche Va ranking and price coverage requirements for conditional replacement trades. No forecast model, AC forecast, installation or production configuration change.

# TYN Power Controller — Version 1.04

Focused operator ownership and release correction based on public GitHub commit `e971d2404a0aead498def1e6afc369eb439ad447` (Version 1.03).

- Keep durable operator ARM intent separate from temporary executor authority. Manual profiles can be selected and remain active through missing or rolling Amber pairs, subject to their existing expiry and live physical safety/ownership checks.
- Manual commands still use the serialized writer and verified device readback. Invalid Vo/Va or forecast inputs do not gate an explicit manual profile; physical authority, equipment state, protected SOC reserve for export, and fixed device limits still apply.
- Explicit DISARM clears manual intent, verifies final SAFE, then releases follow-on controller writes. A failed SAFE remains pending for retry; successful release is persisted across restart so later external device changes are not overwritten.
- Verified short SAFE transitions during ordinary market rollover do not immediately emit command/readback health warnings; sustained unresolved failures remain actionable.

Only synthetic offline checks were run. No GitHub write, Home Assistant change, install, or live commissioning was performed.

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
