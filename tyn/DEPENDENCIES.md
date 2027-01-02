# Dependencies and build inputs — Version 1.1.1

## Packaged runtime

- The App starts at `app_entry.py` using `python -B app_entry.py`.
- `requirements.txt` pins the external Python runtime distribution `websockets==16.0`.
- The `websockets` distribution is BSD 3-Clause; retain the existing text in `THIRD_PARTY_NOTICES.md`. See [websockets 16.0 on PyPI](https://pypi.org/project/websockets/16.0/) and the [tagged upstream source](https://github.com/python-websockets/websockets/tree/16.0).
- Other imported runtime modules are Python standard library or first-party TYN modules included in the App image. The source allowlist and package manifest enumerate the release tree.

## Container base

`Dockerfile` uses `python:3.12-slim@sha256:c0f2c86bffc717a7b42cb53ff6022ff5f51f25f355ef496fca4b06b316e78fcd`, described as the pinned official amd64 child manifest. The pinned digest and complete `FROM` line are the package source of truth. See the [official Python image](https://hub.docker.com/_/python).

The base image includes OS-level components not vendored as source in this repository. A final release image should have its resolved image SBOM and applicable base-distribution notices reviewed and retained with release evidence. Do not represent the source-only inventory as a complete legal review of an assembled image.

## Home Assistant and upstream services

Home Assistant Core, Supervisor, ingress, and user-configured HA entities are external platform dependencies. TYN uses the HA API; its manifest disables the Supervisor API and host networking. The declared setup sources plant/tariff/forecast/weather entities from separately configured integrations. Those upstream integrations and their libraries are not bundled or relicensed by TYN.

The repository’s documented test images for Home Assistant Core and Eclipse Mosquitto are test/build evidence only, not production App runtime dependencies. Exact test image versions and digests belong to historical test evidence and must not be mistaken for runtime requirements.

## Scope

This inventory describes the Version 1.1.1 release source tree, dependency pins and manifest. It does not certify arbitrary hardware, integration versions, retailer plans, regions, or deployment environments. Recheck the source allowlist, dependency pins, assembled image SBOM, and notices when reconciling a later release.

The retained `SBOM-test-image.spdx.json` is historical direct-input evidence for an earlier development test image, including that earlier image’s licensing description. It is not a Version 1.1.1 image SBOM or licence declaration; this release’s source is GPL-3.0-only as stated in `LICENSE.txt` and `NOTICE.txt`. No Version 1.1.1 container image build or image qualification is claimed.
