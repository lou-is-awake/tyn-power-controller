# Functional parity and verification — Version 1.01

This candidate preserves the existing forecast, Vo/Va economics, executor and heartbeat ownership, authority gates, arm/disarm persistence, dashboard layout, AC planning, and household load model. The scoped changes are native EV meter input ownership and deduplicated internal health warnings.

## EV meter contract

- Optional paired native HA EV power and cumulative energy inputs support physical or synthetic meters.
- Power is normalized from W/kW and energy from Wh/kWh. True zero, unavailable input, held unchanged states, meter resets, and restart continuity have separate behavior.
- Existing EV planning and calibration remain usable without a meter. Measured site load is decomposed once; a live session and committed plan overlap by maximum contribution.
- Existing external EV metering and notification ownership remains separate. TYN uses existing configured notifications and does not add HA entities.

## Health warning contract

Warnings are informational, derived from existing runtime state, deduplicated on transitions, and cleared on recovery. The external app-running monitor remains separate. No new control gate or long-term recorder retention is introduced.

## Verification boundaries

Offline tests are synthetic. This release does not claim live HA/Supervisor operation, hardware qualification, production changes, or economic backtesting. Exact test commands and counts are recorded in `RELEASE_TEST_SUMMARY.md`.
