# Install manifest — TYN Power Controller — Version 1.00

Human-facing release: Version 1.00. Home Assistant manifest version: `1.0.0` (machine-readable semantic version).

- Repository root: `repository.yaml`; Supervisor App folder and slug: `tyn`.
- Target architecture: amd64.
- Startup: application; manual boot; `init: false`.
- Home Assistant API: enabled. Supervisor API: disabled.
- Ingress: enabled, internal port 8099. Host networking: disabled. No host port declared.
- Defaults: `app_mode: observe_only`, `ownership_handover_verified: false`, all binding maps `{}`, profile seed `{}`, EV reporting false, legacy notifications retired false, notification service empty.
- Native bindings: 22 required roles and six optional roles (`fallback`, `dew`, `humidity`, `room`, `battery_power`, `grid_power`). See `BINDINGS.md`.
- Clean install: no legacy helpers required. Optional migration reads a complete validated 39-role snapshot once.
- Persistent state: `/data/tyn.sqlite3` and other App-owned data under `/data`.
- Entrypoint: `python -B app_entry.py`.
- Python image: Python 3.12 slim, pinned to amd64 manifest digest in `Dockerfile`.
- Python dependency: `websockets==16.0`; BSD 3-Clause notice in `THIRD_PARTY_NOTICES.md`.
- No credentials, site entity IDs, hardware IDs, or site telemetry are intended in the package.
- Version 1.00 targeted offline suite: 96 tests passed before final metadata assembly. Prior production observations are separate historical evidence; this exact package is not yet commissioned.

Final assembled Version 1.00: 96 targeted tests plus one Docker COPY/import and fake-startup packaging test passed (97 total).

Final revision: validated settings Apply works while armed, including normal owned journal state. The API preserves authority and does not write actuators directly; the next normal runtime pass re-evaluates. Stale tokens, pending SAFE recovery and offline state remain blocked. 108 focused/dashboard/packaging tests passed, plus an independent JavaScript gate check. A new full browser rendering test could not run because Chromium is unavailable in the review environment. Earlier RC6 screenshots are historical synthetic evidence, not this updated UI.
