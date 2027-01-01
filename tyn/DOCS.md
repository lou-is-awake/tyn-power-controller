# TYN Power Controller documentation — Version 1.02

This guide describes the TYN Power Controller Home Assistant Supervisor App. It starts manually in observe-only mode and disarmed. Control is a separate, human-approved ownership handover.

## Start here

- [Setup guide](SETUP_GUIDE.md): requirements, repository/local installation path, first start, and profile learning.
- [Bindings reference](BINDINGS.md): required and optional entity roles, types, units, and semantic checks.
- [Operation](OPERATIONS.md): reading Vo/Va, status, safe operation, and troubleshooting.
- [Commissioning and rollback](COMMISSIONING_RUNBOOK.md): backups, one-writer handover, arm/disarm, restoring the prior controller, and removal.
- [Forecaster adaptation](FORECASTER_ADAPTATION.md): model assumptions, household tuning and AI handoff.
- [Optional AI-assisted setup](AI_INSTALL.md): read-only entity mapping safeguards.
- [IP and provenance](IP_PROVENANCE.md): ownership proposal, source lineage, and third-party boundaries.
- [Dependencies](DEPENDENCIES.md) and [third-party notices](THIRD_PARTY_NOTICES.md).

## Product boundary

Vo describes physical energy opportunities under the current plant state and forecast. Va applies confirmed import and feed-in price context to select among available opportunities. Missing data remains missing; stale observations do not become current measurements, and a missing grid-power chart sample is not a zero. Forecasts and plans are estimates, not a meter reading or guaranteed economic result.

Only the configured Home Assistant entity contract is in scope. A successful configuration or synthetic test does not qualify arbitrary inverter firmware, regions, retailers, or upstream integrations. Commissioning must verify actual readbacks and protections at the target installation.

## Candidate and historical evidence

Version 1.01 is based on the exact public Version 1.00 baseline and implements the scoped EV meter and health warning maintenance fixes. The candidate regression suite is documented in `RELEASE_TEST_SUMMARY.md`; synthetic offline tests do not establish broad hardware qualification. No live commissioning of this exact package is asserted. See [release notes](RELEASE_NOTES.md).


Version 1.01 offline verification: 116 focused tests ran (114 passed, 2 skipped); full discovery ran 325 tests (323 passed, 2 skipped). See `RELEASE_TEST_SUMMARY.md` for focused coverage and live-testing limits.
