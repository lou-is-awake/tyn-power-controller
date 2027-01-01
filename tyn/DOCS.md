# TYN Power Controller documentation — Version 1.07

These guides describe Version 1.07 (Supervisor version `1.0.7`). Offline regression tests passed; no current-release desktop/landscape review or live HA validation is claimed.

## Current guides

- [Setup](SETUP_GUIDE.md): prerequisites, installation, configuration, first start, upgrades and private profile import.
- [Bindings](BINDINGS.md): every native, optional, legacy and commissioning-only role, its units and source contract.
- [Operations](OPERATIONS.md): Vo/Va, Q1–Q4, forecast status, dashboard meanings, troubleshooting, ARM and health warnings.
- [Commissioning and rollback](COMMISSIONING_RUNBOOK.md): one-writer transfer, manual control, disarm, removal and retained legacy EV topic migration.
- [Forecaster adaptation](FORECASTER_ADAPTATION.md): model boundaries, EV/AC/PV assumptions, configurable points and safe customization.
- [AI-assisted setup](AI_INSTALL.md): read-only mapping review and privacy boundaries.
- [Dependencies](DEPENDENCIES.md): runtime, image and upstream platform dependencies.
- [IP provenance](IP_PROVENANCE.md), [third-party inventory](THIRD_PARTY_INVENTORY.md) and [third-party notices](THIRD_PARTY_NOTICES.md).
- [Changelog](CHANGELOG.md) and [Version 1.07 verification summary](RELEASE_TEST_SUMMARY.md).
- [Source allowlist](SOURCE_ALLOWLIST.md): shipped file classes and privacy exclusions.

## Release boundary

Version 1.07 bounds process-local heartbeat diagnostics, documents held-state load/AC learning, reduces redundant SQLite writes and prunes climate history hourly. The previous actuator precision correction and dashboard are unchanged. The full offline suite passed; no current-release desktop/landscape browser review or live device verification is claimed. The developer’s one-install use report applies to Version 1.05 only. Synthetic tests do not establish general hardware qualification. No support, update or compatibility promise is made.
