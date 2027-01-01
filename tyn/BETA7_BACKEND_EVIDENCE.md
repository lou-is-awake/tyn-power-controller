# Beta 7 backend evidence

## Finding

The native host already kept a valid unchanged SOC eligible through the approved same-plant battery-power proxy. Its `Plant` retained the original SOC timestamp and carried a separate `soc_lease_until`. The host forecast adapter then copied only `Plant.observed` into `ForecastInputs.observed_at`. `ForecastProvider.snapshot()` independently required `now - observed_at < 120`, so at the SOC direct-freshness boundary it rejected a still-valid proxy-qualified plant as `stale plant observation`. The executor received no valid forecast result and returned to SAFE.

The pre-fix failure was reproduced in the isolated native fixture at the boundary with a valid proxy and fresh required load. The traceback terminated in `forecaster.py` at the independent hard-coded age check. This was not an Amber pair mismatch: the synthetic current pair was confirmed and the pure Vo/Va record remained valid in prior state.

The parent separately supplied live read-only evidence showing prompt initial cap transitions after confirmed pairs, followed by mid-interval zero-export transitions around the unchanged-SOC 120-second boundary while same-plant battery-power reports continued. This candidate was not tested against live HA, so the source-path match is a diagnosis supported by the deterministic reproduction, not an independently observed production fix.

## Correction

`ForecastInputs.observation_valid_until` carries the already-existing source qualification deadline separately from `observed_at`. `Source._snapshot()` sets it from `Plant.soc_valid_until()`. The pure provider checks `observed_at <= now < observation_valid_until`, defaulting to the old `observed_at + 120 seconds` rule for existing callers that provide no lease. The output's `Snapshot.observed_at` and `measurements.timestamp` continue to use the actual SOC report timestamp.

This allows no extra time: direct SOC still expires at its original 120-second deadline, and proxy-qualified SOC expires at the existing 120-second battery-power lease. Once the proxy expires, the source reports SOC unavailable, the forecast is rejected, and the executor falls back to SAFE. Fresh recovery is re-evaluated through the existing app path.

## Deterministic evidence

- Native composition regression feeds fresh same-plant power and load reports every five seconds with an unchanged SOC. It exercises actual `Source` → `HostForecast` → `ForecastProvider` → Vo/Va → executor → Fake gateway. The armed export remains at the normal configured 10 kW cap across direct-to-proxy and does not write zero export; a later fresh SOC report restores direct qualification without a release/rearm cycle.
- Negative native composition regression stops battery-power reports while keeping required load current. At proxy expiry the app writes SAFE/zero export, keeps the explicit operator request, and resumes only after a fresh proxy report and full re-evaluation.
- Pure provider tests prove the actual SOC timestamp is retained, the lease boundary is exclusive, invalid/non-finite leases are rejected, and a caller without a lease retains the former 120-second behavior.

Commands and results:

```text
python3 -B -m unittest test_soc_power_proxy test_forecast_provider -q
Ran 34 tests — OK

python3 -B -m unittest discover -q
Ran 268 tests — OK (2 skipped)
```

The complete suite therefore reports 266 passed and 2 skipped. No historic replay was needed because no decision equations, forecasts, economics, prices, or actuator-policy rules changed.

## Scope and remaining limits

Changed for this correction: `host.py`, `forecaster.py`, `test_soc_power_proxy.py`, `test_forecast_provider.py`, and Beta 7 version/provenance/test documentation. The earlier Beta 6 backend API/logging changes remain in the working source. Dashboard HTML/CSS/JS is unchanged by this correction.

No live HA reads or writes, device control, repository push, or deployment were performed. The candidate has not confirmed this exact issue on the installed plant after correction. A commissioned read-only/authorized test should observe direct SOC → proxy-qualified unchanged SOC → fresh SOC, confirm `measurements.timestamp` remains the actual SOC report time, and verify device state independently. That is a remaining live commissioning check, not an offline pass.
