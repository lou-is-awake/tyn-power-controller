# 0.9.29 development delta

Baseline: 0.9.23 development candidate, archive SHA-256 `d425ce3a79e85c119975f4e6656a4e62752e01f80406fba89aa1e05e1a3fc74e`. This is an offline development checkpoint, not a commissioning or parity-complete release.

## Recorder and learner parity

- Recorder/model history retains valid held PV and SOC values independently of the existing live-dispatch freshness check. Invalid or unavailable sensor states remain excluded.
- The adaptive PV learner advances on every aligned observation cycle. An incomplete bin uses its existing reject/decay/reset transition rather than being silently skipped.
- Aligned local aggregate reconstruction accepts event-timed held readings across up to a five-minute gap. A regression covers irregular timestamps and the difference from live dispatch freshness.
- Profile recalibration makes one seven-local-day aggregate attempt after 04:00 per local day. It retains the previously qualified 24-hour profile when current history is incomplete. A process-local day guard survives rollback of a later observation transaction; successful attempts persist the durable day marker for restart. The local event-history result has not been proven identical to Home Assistant Recorder for every irregular history.

## PV shading provenance

- The app reads the built-in `zone.home` state once through its authenticated read-only Supervisor API during startup.
- Valid latitude/longitude attributes feed the existing NOAA solar-position and horizon-mask model. Coordinates are not embedded or persisted.
- Missing/invalid zone data leaves the shade adjustor unqualified; no coordinates are guessed. This is not an additional native binding or recurring poll.

## Dashboard

- The duplicate JavaScript lexical binding was removed so the inline page can render.
- Cards and plan fields become a single column at viewport widths up to 640px. A local synthetic fake-host page was reviewed at desktop and at a 500px viewport; the viewport had no horizontal document overflow.
- The exact private 14-view Lovelace YAML was inspected for its real view/card structure; private configuration is not bundled. TYN maps the functions to its own responsive ingress UI. The old custom cards were not supplied as renderable components, so no card-level or pixel-equivalence claim is made.

## EV session and migration parity

- Preserve active migrated heating/cooling expectation values on the first 09:00 reset when the manual latch belongs to the current Sydney assessment day. Explicit ON and OFF remain distinct through restart; expired/unlatched values still reset.

- Active EV-session stop observation now proceeds from fresh total load when AC is stale; fresh AC is still required before a session can start.
- Optional paired legacy manual heat/cool flags preserve only AC forecast preferences whose actual HA state-change timestamp belongs to the current Sydney 09:00-to-09:00 assessment day. They remain distinct from inverter authority and expire at the next 09:00 reset.
- The raw Solcast and adjusted PV timeline series from 0.9.26 remain aligned at source timestamps.

## Verification

`python3 -B -m unittest discover -q` from `tyn/`: 242 tests ran, 240 passed, 2 opt-in 90-second heartbeat stress tests skipped. No live HA, hardware, GitHub, deployment, full historical replay, or production operation was performed.
