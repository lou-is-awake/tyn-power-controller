# Dashboard task map and beta.4 rendering notes

TYN keeps one responsive Home Assistant ingress page rather than recreating the legacy Lovelace dashboard as a second HA dashboard or entity set. This map is functional, not pixel-equivalent: the legacy custom card implementations were not bundled as runnable frontend components.

| Existing view | TYN destination | Current display | Evidence / limit |
|---|---|---|---|
| Main Status | Overview | App state, SOC/reserve, PV/load, grid, confirmed price pair, next action, preview | Runtime-backed synthetic dashboard state |
| Controls | Reserve & manual controls; Health & dispatch | Capability-gated actions and release state | Fake-gateway and ingress tests; physical control not tested here |
| System Model | Settings → Forecast model; Health → Forecast readiness | Adaptive PV state, source times, qualification and load-profile status | Native runtime dashboard serialization tests |
| Plans & Rules | AC & EV; Settings | EV plan, AC schedule, reserve, sell cutoff and price settings | Focused settings validation tests |
| Diagnostics | Health & dispatch | Input quality, readback, pipeline timestamps and action audit | Runtime-backed dashboard state; errors are redacted to stage/type |
| EV Plan | AC & EV | SOC/Duration plan method, start, target/duration, session status | Synthetic native provider tests; live vehicle meter not commissioned |
| AC Forecast | AC & EV | Phase, forecast expectations, schedule and hard cutoff | Existing forecast/control tests; no AC hardware command in observe-only |
| Price & Reserve Rules | Settings; Reserve & manual controls | Price thresholds, three reserve blocks and normal sell cutoff | Settings and engine guards; no policy threshold changed in beta.4 |
| EV Calibration | EV settings | Charger current, power factor, and kWh per SOC point | Offline form and validation; physical calibration unverified |
| Dispatch Execution | Health & dispatch | Controller/readback/release state | Independent safety and fake readback tests; no live device test |
| Forecast & Prices | Solar, load & economics | Vo quantities, Va alternative, 30-hour chart and price series | Current forecast/dashboard tests; missing coverage stays blank |
| Plant & Communications | Overview; Health & dispatch | Grid, remote state, fault state and input freshness | Native source tests; live same-plant mapping remains private |
| PV Forecast | Settings → Forecast model; Solar, load & economics | Raw source P50 and adjusted PV at matching timestamps | Production dashboard serializer regression; no raw fill at missing times |
| HAEO plan details | Overview preview; Solar, load & economics | Q1–Q4 and separate read-only Va result | Offline engine/provider tests; not a live HAEO comparison |

## Beta.4 UX acceptance notes

- **EV plan controls:** SOC or Duration radio selection; local start times on 15-minute boundaries, available within the next 24 hours; SOC inputs use whole percentages; duration steps by 0.5 hour up to 24 hours.
- **SOC units:** display and input use whole percentages. Stored policy fractions are converted at the UI boundary. A stored `0.2` cutoff displays as 20%; an explicit edit of 2 stages 2%.
- **Settings placement:** EV calibration is under EV settings; AC hard cutoff and schedule are under AC settings; the three reserve schedule blocks are under Backup SOC Glide. The 450-minute cutoff is shown as 07:30 Sydney local. Durations of an hour or more render in hours.
- **Vo quantities:** Q1 Required grid import, Q2 Sellable battery surplus, Q3 Unstorable excess solar, Q4 Recommended battery headroom. Tap-open help defines the physical deadline/meaning of each quantity. Va only displays published covered price alternatives.
- **Chart:** rolling 6-hour history and 24-hour forecast, mapped to actual timestamps on a 30-hour time axis. Sydney local labels, a NOW divider, fixed −14 to +14 kW power scale and zero line. PV positive; load negative for display; battery source positive charge/negative discharge is inverted for display so ESS discharge is positive and charging negative. SOC is a shaded 0–10 overlay representing 0–100%, with hover values and no separate SOC axis. Price series use the right-side scale with import dashed and FiT dotted. Negative prices remain negative; −0 is shown as 0. No series is filled or extrapolated. Historical samples come from the existing app-owned store; ESS/SOC future samples appear only when a current-slot Vo plan provides them.
- **Price formatting:** if `abs(AUD/kWh) < 1`, display cents per kWh (`0.095` → `9.5¢/kWh`); at `abs(value) >= 1`, display dollars per kWh. Stored values are not modified.
- **Timing:** API state separates confirmed pair, Vo precompute, Va resolve, advisory publication, and browser render timestamps. Each processing stage exposes its own elapsed duration; transport/API round-trip time is not labelled as Va compute time.

## Verification and limits

The beta.4 synthetic disarmed dashboard was rendered in a desktop browser. The visible UI showed the overview, Q1–Q4, chart axes/zero/NOW marks, and price formatting. The environment blocked DevTools on the local page, so a narrow-viewport browser screenshot was not obtained. The 640px single-column breakpoint is present in CSS and source checks; no mobile screenshot is claimed.

The chart has no new HA subscription or history query. It reads app-owned samples already recorded during ingest. Missing historical or future ESS/SOC data is an explicit gap. No actual household readings, mappings, or private dashboard IDs are included in this package.
