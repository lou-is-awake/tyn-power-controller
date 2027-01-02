# TYN Power Controller — Version 1.1.2

> **As-is, operator-configured reference implementation. Not recommended for plug-and-play installation.** No support commitment, promised updates or compatibility guarantee. The App/runtime and Supervisor version are `1.1.2`. Version 1.1.2 corrects the automated sale actuator mapping while retaining the preceding DISARM observation, recurring EV forecasts, staged curtailment setting, dashboard and diagnostic logging improvements. The prior native-input recovery, health warnings and Recorder-backed learning remain. See [`tyn/CHANGELOG.md`](tyn/CHANGELOG.md) for the concise release history. Inspect, adapt and validate the code before commissioning. The licence defines reuse rights, not this operational guidance.

**Hardware scope: Sigenergy SigenStor.** TYN was developed against a Sigenergy system exposed to Home Assistant via sigenergy2mqtt. Its executor uses Sigenergy's EMS work-mode semantics and claims no compatibility with any other inverter brand. Other Sigenergy owners can configure their own entity bindings, subject to verifying their installation-specific limits, mode options, readbacks and protection settings; no model or firmware support matrix is claimed.

TYN is particularly well suited to solar-and-battery households on dynamic electricity tariffs with a reasonably predictable base load and intermittent but significant energy demands, such as EV charging and air conditioning. It combines historically learned household consumption with planned EV charging and weather-informed AC forecasts to anticipate how the household expects to use energy, rather than relying solely on past routines. The optimiser makes battery import and export decisions around those needs, without dictating when household activities must occur.

EV and AC forecasts are planning assumptions and preferences, not commands to start a charger or operate air conditioning. TYN’s
separate inverter control capability requires documented control bindings and
a human-approved, single-owner commissioning handover.

After explicit DISARM, TYN first completes the verified SAFE handover. It then continues to observe, forecast and calculate Vo/Va for debugging and data continuity, with no actuator executor or heartbeat checks. The displayed calculation is advisory, not an executed command. Stop the App using Home Assistant’s normal App Stop function if the process itself should cease. Each weekday EV forecast can be independently enabled, with a persistent time and duration. All seven rules are disabled on new installations and upgrades until deliberately applied. AC weather forecasting remains automatic; manual AC expectations apply to the current assessment day, not a new weekly schedule.

TYN presents two related views:

- **Vo (volume)** shows physical energy opportunities given plant state,
  reserve, load and solar forecasts.
- **Va (value)** applies confirmed import and feed-in prices when selecting
  among those opportunities.

A physical opportunity can appear in Vo without Va selecting it. The operating
priority is to avoid avoidable grid imports first, then maximize the value of
captured PV that remains after forecast demand and reserve needs. Neither view
promises savings, profit, or a particular physical outcome.

## Who it is for

TYN is for a Home Assistant operator who understands the installation’s
entities, can check state, units, freshness and forecast attributes, and can
maintain a single controller as the only writer. It is not a universal
inverter, tariff, or retailer optimizer.

## Known setup and compatibility

TYN consumes operator-configured plant, tariff, weather, and forecast inputs. The package expects the generic entity semantics described in [`tyn/BINDINGS.md`](tyn/BINDINGS.md), including confirmed, aligned import and feed-in price legs. Binding examples are placeholders; configure entity units to match the documented bindings. Local display, schedule and day-boundary behavior currently uses Australia/Sydney; there is no install-time time-zone option. See `tyn/FORECASTER_ADAPTATION.md` before attempting source-level regional changes.

This describes the known configuration shape, not a hardware or regional
support matrix. Exact inverter model and firmware, electrical topology,
retailer plan, tariff region, HA/Supervisor version and upstream integration
versions are not certified here. TYN was developed and tested against one reference installation. See the current verification summary for the precise scope of offline tests; these results do not establish general hardware compatibility or live commissioning.

The release manifest targets amd64 Home Assistant Supervisor Apps, HA API
access and Supervisor ingress. It declares no host networking or host port.
See [`tyn/DEPENDENCIES.md`](tyn/DEPENDENCIES.md) for runtime and build inputs.

### Reference input stack and actuator bindings

The reference installation uses sigenergy2mqtt for Sigenergy plant observations and control, Amber Express for aligned confirmed import and feed-in prices, Solcast for PV forecasts, and BOM weather. Household load, AC power and optional native EV metering are mapped from the operator's existing Home Assistant entities. The [entity bindings reference](tyn/BINDINGS.md) documents all 31 native roles (22 required, nine optional) and the six commissioning-only control aliases.

The executor's five EMS option strings and command meanings are specific to Sigenergy, not generic interchangeable inverter controls. See the [Sigenergy actuator contract](tyn/BINDINGS.md#sigenergy-actuator-contract) for exact strings, units, software validation ceilings, and installation-specific limit checks. Entity IDs can be changed in the bindings; different hardware behavior cannot be made compatible merely by remapping names.

## Install, observe, and commission

Install through the Home Assistant Apps repository workflow if the Supervisor can access the stable default branch (`main`), or use a local App checkout. The `dev` branch is for development and deliberate testing, not the normal installation channel. Developers may use it as their sole TYN installation for testing; never run two active controllers or bypass commissioning. TYN is not an official Home Assistant Store listing. Fork and adapt the source before commissioning on a different installation.

Start with the [installation prerequisite checklist](INSTALLATION.md), then follow [`tyn/SETUP_GUIDE.md`](tyn/SETUP_GUIDE.md). The App starts manually,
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

No support, maintenance or future updates are promised. For tuning see [Forecaster adaptation](tyn/FORECASTER_ADAPTATION.md).

## Project, license and provenance

Product: TYN Power Controller. Internal App slug: `tyn`.

Licensed under GNU GPL version 3 (GPL-3.0-only). Distributed derivatives must comply with the applicable corresponding-source obligations; private forks need not be published. Commercial use is permitted. See [LICENSE.txt](LICENSE.txt) and [NOTICE.txt](NOTICE.txt). See [IP provenance](tyn/IP_PROVENANCE.md) and [third-party notices](tyn/THIRD_PARTY_NOTICES.md).
