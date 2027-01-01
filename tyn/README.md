# TYN Power Controller — Version 1.00

> **As-is, site-specific reference implementation. Not recommended for plug-and-play installation.** No support commitment, promised updates or compatibility guarantee. Tested only in the original installation; others should inspect, adapt and validate the code before commissioning. The licence defines reuse rights, not this operational guidance.

TYN plans electricity buying and selling around the owner’s household
priorities. It learns a basic load profile and accepts owner-configured EV and
air-conditioning plans so price optimization can account for intended use,
rather than forcing lifestyle changes to fit a generic schedule.

EV and AC plans are forecasts/preferences. Do not interpret them as a command
to start a charger or operate an AC unit. Separately configured inverter
control is gated by ownership, readback, safety and arm state.

**Vo** is the physical energy volume available under the configured plant,
load, reserve and forecast. **Va** is the value-oriented selection using
confirmed import and feed-in prices. Vo can show an opportunity that Va does
not select. Neither promises savings or profit.

## Setup

1. Use the [setup guide](SETUP_GUIDE.md).
2. Map exact existing HA entities using [BINDINGS.md](BINDINGS.md).
3. Keep `app_mode` as `observe_only`, handover false, `control_bindings` `{}`,
   and `legacy_bindings` `{}` for a clean install.
4. Start manually and inspect input health and logs.
5. Use the [commissioning and rollback runbook](COMMISSIONING_RUNBOOK.md) only
   for a separately approved, single-owner cutover.

See [operations](OPERATIONS.md), [all documentation](DOCS.md), and
[AI-assisted mapping boundaries](AI_INSTALL.md).

## Support and compatibility

The documented known site uses Sigenergy data via `sigenergy2mqtt`, Amber
Express, and Solcast. Entity roles and expected units/states are in
`BINDINGS.md`. The examples assume AUD/kWh; the dated profile seed schema uses
Australia/Sydney day boundaries. No broad hardware, retailer, tariff-region,
or integration-version qualification is claimed.

The original installation has been observed operating with confirmed Vo/Va decisions and executor readbacks. This does not establish qualification for any other installation.

No support, maintenance or updates are promised. Read [FORECASTER_ADAPTATION.md](FORECASTER_ADAPTATION.md) before changing household assumptions. GNU GPL version 3 (GPL-3.0-only); see [LICENSE.txt](LICENSE.txt) and [NOTICE.txt](NOTICE.txt). See [IP_PROVENANCE.md](IP_PROVENANCE.md), [DEPENDENCIES.md](DEPENDENCIES.md) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
