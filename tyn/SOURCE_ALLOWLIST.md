# Source allowlist — Version 1.1.2

This source tree is TYN Power Controller Version 1.1.2; Supervisor machine version is `1.1.2`. This development iteration retains completed-DISARM observer operation and recurring EV forecasting, editable curtailment, simpler dashboard display and bounded diagnostic logging. Automated sale mapping preserves the separate grid export and whole-ESS discharge ceilings. The release summary records actual verification scope; no live installation qualification is claimed. The manifest and `tyn/SHA256SUMS` cover the shipped runtime source, tests, generic examples, configuration, licence/notices and operator documentation, excluding their self-references.

## Current documentation shipped

- Project overview: `README.md`; App-local navigation: `tyn/README.md`; guide index: `tyn/DOCS.md`.
- Install and map: `INSTALLATION.md`, `tyn/SETUP_GUIDE.md`, `tyn/BINDINGS.md`, `tyn/AI_INSTALL.md`.
- Operate, customize and commission: `tyn/OPERATIONS.md`, `tyn/FORECASTER_ADAPTATION.md`, `tyn/COMMISSIONING_RUNBOOK.md`.
- Runtime/build and rights: `tyn/DEPENDENCIES.md`, `tyn/IP_PROVENANCE.md`, `tyn/THIRD_PARTY_INVENTORY.md`, `tyn/THIRD_PARTY_NOTICES.md`.
- Release record: `tyn/CHANGELOG.md`, `tyn/RELEASE_TEST_SUMMARY.md`.

The package contains no actual entity maps, credentials, household telemetry, private replay rows, private Library IDs, hostnames, serials or observation exports. Binding and installation examples are generic. Tests and release verification are synthetic/offline, including `test_disarm_observer.py`, `test_ev_weekly_schedule.py`, `test_dashboard_ui_revision.py`, `test_operational_logging.py`, and the chart/UI Node regression.

Legacy beta/RC evidence, development and parity notes, and superseded commissioning gates are intentionally excluded from this release package. The original files remain in public repository history; they are not part of this source package.
