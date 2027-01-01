# RC3 dashboard evidence

## Candidate and scope

- Candidate: **TYN Power Controller 1.0.0-rc.3**, dashboard-only offline refresh.
- Exact baseline: refreshed RC2 archive SHA-256 `4c8b10382305c160f04f9a85d9f167ab31db899e9b164e72ca561922fcc1bbb7`.
- Changes are limited to dashboard labels and chart-only grid history sampling. No Vo/Va engine, forecasts, tariff/economic rules, executor, heartbeat, gateway, authority, control policy, or identity changes.
- A generic example for the optional grid input is `sensor.example_grid_power`: watts, positive import and negative export. It remains display-only and is not passed to Vo/Va or the executor.
- No live HA read/write, device command, deployment, repository push, or historical economic replay was performed.

## Va status

A completed neutral self-consumption result now shows **Not applicable** for both Hedge and Wait alternative, because neither comparison applies to that neutral result. Missing, pending, blocked, and not-evaluated outcomes retain their existing unavailable/not-evaluated labels. An observation may not be inferred from the device profile or a stale record.

## Chart and grid history

The synchronized plots retain the shared Australia/Sydney −6/+24-hour window, timestamp-width 5/30-minute intervals, signed grid direction, separate buy and FiT prices, and the SOC/reserve percent overlay. Forward physical lines use only covered provider forecast data and the existing cached Vo physical baseline; forward bars are labelled as a physical baseline, never an actual Va schedule. True zero and missing intervals remain distinct.

Grid-power updates are held in memory and reduced to time-weighted one-minute sample-and-hold means inside the normal observation transaction. Incomplete minutes are omitted. Chart pruning runs at the daily chart-history boundary, not for every grid event. A deterministic regression with +1 kW for 30 seconds then −1 kW for 30 seconds records a true 0 kW mean; a stale/missing interval remains absent. The history change does not invoke planning or create a device command.

## Verification

- Full routine suite from `tyn/`: `python3 -B -m unittest -q` — **298 run, 296 passed, 2 existing opt-in long-duration heartbeat tests skipped**.
- Focused chart/status/grid tests: `python3 -B -m unittest -q test_ha_app.HAAppTests.test_optional_grid_power_ingest_is_chart_only_on_first_event test_dashboard_two_chart test_observe_preview_and_transactions` — **43 passed**.
- Browser ran the packaged HTML and `NativeDashboardRuntime` state through a loopback synthetic fixture; HTTP 200, no JavaScript errors. Neutral comparisons rendered as Not applicable; blocked status did not render as neutral. It used 72 synthetic five-minute historical records per chart series and 148 covered native forecast intervals, including timestamped physical baseline, SOC, reserve, and paired prices.
- Screenshots use synthetic-only data: desktop 1440×1000, phone portrait 412×915, and phone landscape 915×412. Portrait viewport inspection showed header y=0..66, navigation y=860..915, and no overlap with the visible recommendation card. Landscape showed both charts without editing or refreshing the backend.
- JavaScript syntax check and archive/manifest integrity checks passed.

Synthetic UI values are not site telemetry. Two existing opt-in long-duration heartbeat tests remain skipped; no live commissioning evidence is claimed.
