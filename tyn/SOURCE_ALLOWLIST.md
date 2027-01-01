# Source allowlist — Version 1.07

This source tree is TYN Power Controller Version 1.07; Supervisor machine version is `1.0.7`. This maintenance release bounds process-local heartbeat diagnostics, clarifies held-state learning, reduces redundant SQLite writes and prunes climate history hourly. It introduces no dashboard updates. Offline verification is recorded in the release summary; no live deployment or current-release browser review is claimed. It includes the runtime source, tests, configuration, generic examples, license/notices and the current operator documentation listed below. The manifest and `tyn/SHA256SUMS` cover the shipped source tree (excluding their self-references). The two new offline regression modules are `tyn/test_heartbeat_retention.py` and `tyn/test_db_write_tightening.py`.

## Current documentation shipped

- Project overview: `README.md`; App-local navigation: `tyn/README.md`; guide index: `tyn/DOCS.md`.
- Install and map: `tyn/SETUP_GUIDE.md`, `tyn/BINDINGS.md`, `tyn/AI_INSTALL.md`.
- Operate, customize and commission: `tyn/OPERATIONS.md`, `tyn/FORECASTER_ADAPTATION.md`, `tyn/COMMISSIONING_RUNBOOK.md`.
- Runtime/build and rights: `tyn/DEPENDENCIES.md`, `tyn/IP_PROVENANCE.md`, `tyn/THIRD_PARTY_INVENTORY.md`, `tyn/THIRD_PARTY_NOTICES.md`.
- Release record: `tyn/CHANGELOG.md`, `tyn/RELEASE_TEST_SUMMARY.md`.

The package contains no actual entity maps, credentials, household telemetry, private replay rows, private Library IDs, hostnames, serials or observation exports. Binding and installation examples are generic. Tests and release verification are synthetic/offline.

Legacy beta/RC evidence, development and parity notes, and superseded commissioning gates are intentionally excluded from this release package. The original files remain in public repository history; they are not part of this source package.
