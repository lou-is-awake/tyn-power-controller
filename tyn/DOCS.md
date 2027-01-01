# TYN Power Controller documentation — Version 1.00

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

Version 1.00 is assembled from the independently verified candidate and a narrowly corrected EV lease boundary. The targeted suite passed 96 offline tests; prior production observations are separate and do not establish broad hardware qualification. No live commissioning of this exact package is asserted. See [release notes](RELEASE_NOTES.md).

Final assembled Version 1.00: 96 targeted tests plus one Docker COPY/import and fake-startup packaging test passed (97 total).

Final revision: validated settings Apply works while armed, including normal owned journal state. The API preserves authority and does not write actuators directly; the next normal runtime pass re-evaluates. Stale tokens, pending SAFE recovery and offline state remain blocked. 108 focused/dashboard/packaging tests passed, plus an independent JavaScript gate check. A new full browser rendering test could not run because Chromium is unavailable in the review environment. Earlier RC6 screenshots are historical synthetic evidence, not this updated UI.
