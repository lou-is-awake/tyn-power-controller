# TYN Power Controller — Version 1.00

**Public source release; not a claim of hardware commissioning or broad compatibility.**

- Dashboard: synchronized market/energy charts, valid zero versus missing, stable Q1–Q4 disclosure, signed grid display and status clarity.
- EV: exact plan and effective live-session lease power-time overlap without splitting confirmed price intervals; no planned continuation without fresh evidence.
- Restart: durable operator ARM/DISARM intent; SAFE and fresh checks required; no stale authorization. Fail-closed DISARM marker.
- Engine, executor, heartbeat, bridge, native I/O and physical limits unchanged.
- GPL-3.0-only, developer attribution, dependency notices, complete setup and adaptation guides.

Targeted offline verification: 96 tests passed. Prior RC6 synthetic browser checks apply to unchanged dashboard source. Full application suite and physical commissioning were not performed. Site-specific reference, no support or compatibility guarantee.

Final assembled Version 1.00: 96 targeted tests plus one Docker COPY/import and fake-startup packaging test passed (97 total).

Final revision: validated settings Apply works while armed, including normal owned journal state. The API preserves authority and does not write actuators directly; the next normal runtime pass re-evaluates. Stale tokens, pending SAFE recovery and offline state remain blocked. 108 focused/dashboard/packaging tests passed, plus an independent JavaScript gate check. A new full browser rendering test could not run because Chromium is unavailable in the review environment. Earlier RC6 screenshots are historical synthetic evidence, not this updated UI.
