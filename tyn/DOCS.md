# TYN Power Controller documentation — Version 1.08

These guides describe Version 1.08 (Supervisor version `1.0.8`). Offline regression tests passed; no current-release desktop/landscape review or live HA validation is claimed.

## Current guides

- [Installation prerequisites](../INSTALLATION.md): check the requisite upstream data and Sigenergy control bindings before installation.
- [Setup](SETUP_GUIDE.md): prerequisites, installation, configuration, first start, upgrades and private profile import.
- [Bindings](BINDINGS.md): every native, optional, legacy and commissioning-only role, its units and source contract.
- [Operations](OPERATIONS.md): Vo/Va, Q1–Q4, forecast status, dashboard meanings, troubleshooting, ARM and health warnings.
- [Commissioning and rollback](COMMISSIONING_RUNBOOK.md): one-writer transfer, manual control, disarm, removal and retained legacy EV topic migration.
- [Forecaster adaptation](FORECASTER_ADAPTATION.md): model boundaries, EV/AC/PV assumptions, configurable points and safe customization.
- [AI-assisted setup](AI_INSTALL.md): read-only mapping review and privacy boundaries.
- [Dependencies](DEPENDENCIES.md): runtime, image and upstream platform dependencies.
- [IP provenance](IP_PROVENANCE.md), [third-party inventory](THIRD_PARTY_INVENTORY.md) and [third-party notices](THIRD_PARTY_NOTICES.md).
- [Changelog](CHANGELOG.md) and [Version 1.08 verification summary](RELEASE_TEST_SUMMARY.md).
- [Source allowlist](SOURCE_ALLOWLIST.md): shipped file classes and privacy exclusions.

## Release boundary

Version 1.08 adds bounded native-input reconnect, independent persistent-fault reporting, HA Recorder-backed recovery of adaptive PV and seven-day household load, and consistent current PV-model diagnostics. The existing Vo/Va economic rules, actuator precision, authority and 72-hour heartbeat diagnostics are retained. Offline tests passed; no current-release desktop/landscape browser or live installation test is claimed. No support, update or compatibility promise is made.
