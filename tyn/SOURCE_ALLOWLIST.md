# Source allowlist — Version 1.08

This source tree is TYN Power Controller Version 1.08; Supervisor machine version is `1.0.8`. This maintenance release reconnects native inputs after transport failure, adds bounded persistent warning reminders, uses HA Recorder for historical PV and daily load-profile reconstruction, and reconciles current PV diagnostics. Offline verification is recorded in the release summary; no live deployment or current-release browser review is claimed. The manifest and `tyn/SHA256SUMS` cover the shipped runtime source, tests, generic examples, configuration, licence/notices and operator documentation, excluding their self-references.

## Current documentation shipped

- Project overview: `README.md`; App-local navigation: `tyn/README.md`; guide index: `tyn/DOCS.md`.
- Install and map: `INSTALLATION.md`, `tyn/SETUP_GUIDE.md`, `tyn/BINDINGS.md`, `tyn/AI_INSTALL.md`.
- Operate, customize and commission: `tyn/OPERATIONS.md`, `tyn/FORECASTER_ADAPTATION.md`, `tyn/COMMISSIONING_RUNBOOK.md`.
- Runtime/build and rights: `tyn/DEPENDENCIES.md`, `tyn/IP_PROVENANCE.md`, `tyn/THIRD_PARTY_INVENTORY.md`, `tyn/THIRD_PARTY_NOTICES.md`.
- Release record: `tyn/CHANGELOG.md`, `tyn/RELEASE_TEST_SUMMARY.md`.

The package contains no actual entity maps, credentials, household telemetry, private replay rows, private Library IDs, hostnames, serials or observation exports. Binding and installation examples are generic. Tests and release verification are synthetic/offline.

Legacy beta/RC evidence, development and parity notes, and superseded commissioning gates are intentionally excluded from this release package. The original files remain in public repository history; they are not part of this source package.
