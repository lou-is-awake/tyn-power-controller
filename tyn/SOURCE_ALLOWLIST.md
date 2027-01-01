# Source allowlist — TYN Power Controller — Version 1.00

This package contains the native Supervisor manifest, runtime/source, user documentation, generic binding examples, synthetic tests, functional parity matrix and candidate evidence. It excludes actual entity maps, credentials, household telemetry, historical per-slot replay rows, private Library IDs, hostnames, serials and private observation exports.

The app identity is `tyn`; UI/catalog name is **TYN Power Controller** and project name is **Rain Pass Sky Green**. Earlier `kairos` names occur only in explicit migration/rollback and historical parity references. Default app mode is observe-only; no control gateway, EV MQTT publisher, or notification recipient is enabled by default.

`FUNCTIONAL_PARITY_MATRIX.md` lists the exact 32 retiring automations, 15 scripts, 101 helper candidates, six former MQTT sensor consumers, preserved garage/grid/person/upstream scope, UI/settings paths, test evidence and remaining deployment gates. The matrix does not claim that a legacy consumer was observed removed from a live HA installation.

Beta 8 retains this sanitized allowlist and adds only backend API behavior/tests and evidence for verified SAFE release responses, production simulation-route denial, truthful selection/readback separation, stable settings-field shape, and optimistic settings draft tokens. The Beta 8 affected-route run passed 42 tests; see `RELEASE_TEST_SUMMARY.md` and `CANDIDATE_EVIDENCE.md`. Offline evidence is not physical commissioning or production validation.

RC1 adds integration evidence; generated __pycache__ and bytecode are excluded from the release archive.

RC2 adds the executor/heartbeat SOC lease correction and its focused synthetic regressions and evidence. RC3 changes dashboard presentation, the optional display-only grid binding, and related test fixtures only; no private telemetry or deployment data is included.


RC4 was a version-only repackaging of the accepted RC3 candidate. RC5 starts from the exact RC4 archive SHA-256 recorded in `PROVENANCE.json`.


RC5 changes dashboard presentation/projection, EV plan interval integration, and durable ARM/DISARM preference, with focused tests. It does not modify Vo/Va economic rules. Historical synthetic Playwright results and changed-file scope are summarized in the root acceptance evidence.


RC6 changes only EV aggregation boundaries, fail-closed disarm persistence handling, AC empty/unavailable text and corresponding regression/evidence/package metadata. The engine/executor/heartbeat/bridge/native adapter remain byte-identical to RC5. No live mappings or test telemetry were added.

Version 1.00 includes effective EV lease-edge regressions, GPL licence/notices and updated user documentation. Synthetic test screenshots and historical evidence remain private until publication review. Technical calibration defaults may be site-specific.
