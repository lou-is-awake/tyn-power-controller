# Third-party inventory — Version 1.1.0

## Included or copied material

The Version 1.1.0 release package inventory identifies no vendored third-party source, binary, wheel or runtime logo. AI-assisted first-party source and synthetic offline test evidence are present. The runtime modules and tests use Python standard library plus first-party TYN modules.

`requirements.txt` pins external runtime dependency `websockets==16.0`; its BSD 3-Clause notice is included in `THIRD_PARTY_NOTICES.md`. No wheel is copied into the source package.

## External integrations and platforms

Home Assistant Core, Supervisor, ingress, configured entities, and upstream integration services are external platform components. The documented plant, tariff, forecast, and weather sources are configured by the Home Assistant operator. They are not bundled code and are not granted rights by the TYN notice.

The Dockerfile uses the official Python 3.12 slim image pinned to an amd64 manifest digest. Distribution-level software contained in that base image is an image-build input, not vendored source in this repository. Preserve the resolved final image SBOM and review its applicable notices for each release.

The Home Assistant Core and Eclipse Mosquitto images named in historical test records are test-image evidence, not packaged runtime dependencies.

## Historical records and review boundary

Older headings or descriptions in this file’s history may refer to development candidates. For Version 1.1.0, use `Dockerfile`, `requirements.txt`, `DEPENDENCIES.md`, `THIRD_PARTY_NOTICES.md`, `SOURCE_ALLOWLIST.md`, and `PACKAGE_MANIFEST.json`.

This inventory is a source-tree inventory, not a legal opinion or a claim that all outputs are wholly human-authored. Any copied or ported owner automation should be attributed only to the extent its source and rights-holder are established. No runtime logo or third-party visual asset was identified; recheck added assets and origin before any later release.
