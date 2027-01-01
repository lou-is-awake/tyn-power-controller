# Optional AI-assisted setup — Version 1.00

AI may help review a proposed binding map from read-only Home Assistant definitions. It cannot safely infer an entity from a similar name or grant control authority.

1. Provide read-only access only to the relevant entity definitions and integration metadata.
2. Ask for a per-role proposal checked against `BINDINGS.md`: exact existing entity ID, domain, source integration, state, unit, attributes, timestamp freshness, and any ambiguity.
3. Reject guessed IDs, new helpers, invented forecast arrays, and substitutes that change semantics. Resolve required-role ambiguity with a human who knows the installation.
4. For a clean installation, keep `legacy_bindings` `{}`. If preserving a prior setup, validate the complete 39-role snapshot map; do not provide a partial map. Optional `manual_heat` and `manual_cool` aliases must be paired.
5. Paste the reviewed native map yourself. Keep observe-only, handover false, and control bindings `{}`. Inspect logs and dashboard before any human-approved cutover.
6. Never provide passwords, tokens, or private credentials. Never commit live entity maps, hostnames, serials, site telemetry, or profile seed evidence to the repository.

An AI mapping review does not authorize writing, creating, editing, deleting, starting, stopping, configuring, or arming anything in Home Assistant. It is not approval to transfer control or enable EV reporting or notifications.

## Adapting the forecaster

See [FORECASTER_ADAPTATION.md](FORECASTER_ADAPTATION.md) for source-grounded model assumptions, configurable parameters, tests and the optional AI handoff. Use sanitized data, preserve the forecast contract and independent safety paths. Better forecast fit is not commissioning approval.
