# TYN Power Controller — Version 1.00

**Public source release; not a claim of hardware commissioning or broad compatibility.**

- Dashboard: synchronized market/energy charts, valid zero versus missing, stable Q1–Q4 disclosure and clearer status. Validated settings Apply works while armed without changing authority or directly writing actuators; the next normal runtime pass re-evaluates.
- EV: exact plan and effective live-session lease power-time overlap without splitting confirmed price intervals; no planned continuation without fresh evidence.
- Restart: durable operator ARM/DISARM intent; SAFE and fresh checks required; no stale authorization. Fail-closed DISARM marker.
- Engine, executor, heartbeat, bridge, native I/O and physical limits unchanged from RC4.
- GPL-3.0-only, developer attribution, dependency notices, setup and adaptation guides.

## Verification

108 focused dashboard, runtime and packaging tests passed, including the exact EV lease endpoint regressions, restart intent and fail-closed disarm, armed settings Apply, stale draft token rejection and pending SAFE recovery. A separate JavaScript gate check passed. Earlier RC6 desktop and mobile rendering checks were synthetic; a new complete browser render was not run after the armed-settings change. No full-suite rerun, historical economic replay or hardware commissioning is claimed.

See [release test summary](RELEASE_TEST_SUMMARY.md) for historical test coverage. Site-specific reference implementation, with no support or compatibility guarantee.
