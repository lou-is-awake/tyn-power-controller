# TYN Power Controller documentation — Version 1.1.2

These guides describe TYN Power Controller `1.1.2`, which combines a historically learned household base load with planned EV charging and weather-informed AC forecasts to optimise battery energy supply around expected household demand. The [verification summary](RELEASE_TEST_SUMMARY.md) records the exact tests, their limitations and the release boundary; no live HA validation is claimed.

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
- [Changelog](CHANGELOG.md) and [Version 1.1.2 verification summary](RELEASE_TEST_SUMMARY.md).
- [Source allowlist](SOURCE_ALLOWLIST.md): shipped file classes and privacy exclusions.

## Release boundary

Version 1.1.2 retains monitoring, learning and advisory Vo/Va after verified DISARM, with the actuator executor and heartbeat inactive after release. It supports opt-in recurring EV forecast rules and separates active Controls readbacks from Settings configuration and EV & AC planning. Existing authority checks, economic rules, device limits, native-input reconnect, persistent fault reporting and 72-hour in-memory heartbeat diagnostics are retained. See the current verification summary for scope and remaining limitations. No support, update or compatibility promise is made.

Version 1.1.2 corrects the automated sale-to-actuator mapping and retains the preceding improvements to editable curtailment, internal revision presentation, local-only timestamp display, overview banner removal, and bounded diagnostic logs. See the [consolidated issue](https://github.com/lou-is-awake/tyn-power-controller/issues/8) for live rendered acceptance.
