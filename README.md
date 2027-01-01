# TYN Power Controller — Version 1.00

> **As-is, site-specific reference implementation. Not recommended for plug-and-play installation.** No support commitment, promised updates or compatibility guarantee. Earlier candidates were observed on the original installation; this Version 1.00 package has targeted offline acceptance evidence and is not yet commissioned. Others should inspect, adapt and validate the code before commissioning. The licence defines reuse rights, not this operational guidance.

TYN automates electricity buying and selling around household priorities the
owner configures. It uses the home’s basic load profile and lets the owner
plan EV and air-conditioning loads so the energy plan can reflect how the
house is actually used, rather than asking the household to change its routine
for an optimizer.

EV and AC plans are forecast assumptions and preferences. They are not, by
themselves, commands to start a charger or operate air conditioning. TYN’s
separate inverter control capability requires documented control bindings and
a human-approved, single-owner commissioning handover.

TYN presents two related views:

- **Vo (volume)** shows physical energy opportunities given plant state,
  reserve, load and solar forecasts.
- **Va (value)** applies confirmed import and feed-in prices when selecting
  among those opportunities.

A physical opportunity can appear in Vo without Va selecting it. Neither view
promises savings, profit, or a particular physical outcome.

## Who it is for

TYN is for a Home Assistant operator who understands the installation’s
entities, can check state, units, freshness and forecast attributes, and can
maintain a single controller as the only writer. It is not a universal
inverter, tariff, or retailer optimizer.

## Known setup and compatibility

The documented installation is the original developer’s Home Assistant setup using Sigenergy
plant data exposed through `sigenergy2mqtt`, Amber Express prices, and Solcast
forecasts. The package expects the entity semantics described in
[`tyn/BINDINGS.md`](tyn/BINDINGS.md), including confirmed, aligned import and
feed-in price legs. Its binding examples use AUD/kWh; its dated profile import
schema uses Australia/Sydney local-day boundaries.

This describes the known configuration shape, not a hardware or regional
support matrix. Exact inverter model and firmware, electrical topology,
retailer plan, tariff region, HA/Supervisor version and upstream integration
versions are not certified here. The original installation has been observed operating with confirmed Vo/Va decisions and executor readbacks. This is site-specific evidence, not certification for another site.

The release manifest targets amd64 Home Assistant Supervisor Apps, HA API
access and Supervisor ingress. It declares no host networking or host port.
See [`tyn/DEPENDENCIES.md`](tyn/DEPENDENCIES.md) for runtime and build inputs.

## Install, observe, and commission

Install through the Home Assistant Apps repository workflow if the Supervisor can access the source, or use a local App checkout. TYN is not an official Home Assistant Store listing. Fork and adapt the source before commissioning on a different installation.

Start with [`tyn/SETUP_GUIDE.md`](tyn/SETUP_GUIDE.md). The App starts manually,
observe-only and disarmed, with empty control and legacy maps. Read
[`tyn/OPERATIONS.md`](tyn/OPERATIONS.md) for input status, profiles, and
troubleshooting. Transfer control only using the human-confirmed
[`tyn/COMMISSIONING_RUNBOOK.md`](tyn/COMMISSIONING_RUNBOOK.md).

## Support and limitations

This is an owner-developed project with its functionality shaped around one
known installation. Beyond that installation, behavior is not guaranteed.
Synthetic tests and package checks do not establish safe operation on
different hardware or in another region. Always verify actual entity semantics,
device readbacks, protection settings and a restorable backup. Keep the
existing controller as sole writer until a deliberate handover is complete.

No support, maintenance or future updates are promised. For self-directed household tuning see [Forecaster adaptation](tyn/FORECASTER_ADAPTATION.md).

## Project, license and provenance

Project name: Rain Pass Sky Green. Product: TYN Power Controller. Internal App
slug: `tyn`.

Licensed under GNU GPL version 3 (GPL-3.0-only). Distributed derivatives must comply with the applicable corresponding-source obligations; private forks need not be published. Commercial use is permitted. See [LICENSE.txt](LICENSE.txt) and [NOTICE.txt](NOTICE.txt). See [IP provenance](tyn/IP_PROVENANCE.md) and [third-party notices](tyn/THIRD_PARTY_NOTICES.md).
