# Install manifest — TYN Power Controller — Version 1.03

Human-facing release: Version 1.03. Home Assistant manifest version: `1.0.3` (machine-readable semantic version).

- Repository root: `repository.yaml`; Supervisor App folder and slug: `tyn`.
- Target architecture: amd64.
- Startup: application; manual boot; `init: false`.
- Home Assistant API: enabled. Supervisor API: disabled.
- Ingress: enabled, internal port 8099. Host networking: disabled. No host port declared.
- Defaults: `app_mode: observe_only`, `ownership_handover_verified: false`, all binding maps `{}`, profile seed `{}`, EV reporting false, legacy notifications retired false, health notifications enabled, notification service empty, notification target kind `entity`.
- Native bindings: 22 required roles and nine optional roles (`fallback`, `dew`, `humidity`, `room`, `battery_power`, `grid_power`, `ev_power`, `ev_energy`, `soc_liveness`). See `BINDINGS.md`.
- Clean install: no legacy helpers required. Optional migration reads a complete validated 39-role snapshot once.
- Persistent state: `/data/tyn.sqlite3` and other App-owned data under `/data`.
- Entrypoint: `python -B app_entry.py`.
- Python image: Python 3.12 slim, pinned to amd64 manifest digest in `Dockerfile`.
- Python dependency: `websockets==16.0`; BSD 3-Clause notice in `THIRD_PARTY_NOTICES.md`.
- No credentials, site entity IDs, hardware IDs, or site telemetry are intended in the package.
- Version 1.01 focused acceptance suite: 116 run, 114 passed, 2 opt-in stress tests skipped. Full offline suite: 325 run, 323 passed, 2 skipped. Commands and limits are recorded in `RELEASE_TEST_SUMMARY.md`.
Version 1.01 upgrade: existing Supervisor options and `/data` state remain the source for installed settings and plans. The new EV meter pair is optional and is not inserted into an existing `native_bindings` object. Existing EV plans/calibration remain intact; add both generic EV bindings only when live measurement is configured. `notify_target_kind` defaults to `entity` to preserve the v1.00 notification path; choose `service` only for a notify service alias that is not an entity.
