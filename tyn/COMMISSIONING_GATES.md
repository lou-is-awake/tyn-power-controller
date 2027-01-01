# Remaining commissioning gates — 1.0.0-beta.3 development candidate

1. Pin an amd64 base image digest, build the exact image and record image digest and SBOM.
2. Install in isolated HAOS/Supervisor. Verify Supervisor API, ingress, `/data` persistence, lifecycle, backup/restore and uninstall.
3. If importing an existing setup, apply the optional complete one-time legacy map and verify every migrated setting/learned-state value against backup. Confirm restart no longer needs legacy helpers.
4. Verify established detected EV power against the charger meter in idle, 6 kW/ten-minute, stale, reconnect and restart cases. In isolated HA, keep the existing Integration sensor/entity ID and Recorder statistics while changing its power source.
5. Verify MQTT discovery through Supervisor Core, expiry on disconnect and recovery. The package never opens a broker connection.
6. Disable the legacy EV notification owner, then test the selected notify service, start/stop/overrun messages and at-most-once behavior.
7. Back up every writer and drain/verify the old executor before separate human-approved ownership handover.
8. Prove SAFE, zero export, limits, exceptions, manual expiry and recovery on actual supported equipment, including device readback and single authority.
9. Verify process failure, device-link loss, physical failsafe, command expiry, SPC117 behavior, ingress security and N100-class performance.
10. Obtain separate cutover and arming authorization. No live HA action or hardware approval is implied by this offline candidate.

## SOC liveness proxy

The beta.3 candidate optionally qualifies a valid, available unchanged SOC state from a fresh same-plant battery-power entity in the native binding map. The SOC timestamp is not rewritten. Verify direct versus proxy status and proxy evidence age using the configured entity. If SOC becomes unavailable/invalid, or both SOC state and proxy evidence are stale, SOC remains blocked. This proxy cannot prove that only the SOC state topic is publishing while the entity stays numeric/available and battery power continues reporting. No MQTT subscription or upstream change is used.


## Current parity limits (0.9.29)

The PV shade geometry path now performs one startup read from the built-in `zone.home` state. Missing or invalid geometry leaves the adjustor unqualified and never invents site values. Daily load-profile recalibration is bounded to one attempt after the local 04:00 boundary and preserves the last valid profile on incomplete data. The local telemetry aggregation still has not been proven equivalent to Home Assistant Recorder `get_statistics` for event-timed, irregular samples; the exact private Lovelace YAML was inspected for structure, though legacy custom-card visual parity is not proven. These remain parity/commissioning limits, not reasons to relax dispatch freshness.
