# TYN functional parity and release qualification matrix

**Candidate:** TYN Power Controller 0.9.29 (`tyn` app slug). **Scope:** offline source/configuration parity against the captured legacy automation, script, helper, MQTT and 14-view dashboard inventory. This is not evidence of production cutover. “Offline verified” means source path plus the cited unit/fake-host test; it does not imply a real Supervisor, inverter, vehicle, Recorder or notification service was exercised.

## Release identity and lifecycle

| Requirement | Implementation | Evidence | Status / remaining boundary |
|---|---|---|---|
| Standalone fresh install | Native upstream bindings only; app-owned SQLite/settings; default `observe_only`, disarmed, no gateway/control binding, EV publication off, no notification service. Legacy aliases are optional. | `test_clean_fresh_start_persists_internal_defaults_without_legacy_entities`, `test_clean_upstream_start_accepts_absent_optional_weather_and_room_roles`, `test_first_start_migrates_settings_once_and_restart_never_restores_authority`, `test_native_runtime_startup_clean_decision_manual_and_readback`. | Offline verified. Real clean HAOS installation was not performed for this candidate. |
| Explicit legacy migration | Complete validated legacy map can seed committed policy, learned state and permitted EV/AC preferences. Migration is atomic, versioned and restart-idempotent; authority, force state, timers and cached price are excluded. Optional paired manual heat/cool values carry source `last_changed` and use the legacy Sydney 09:00-to-09:00 assessment day. Pre-reset 08:00 values expire at 09:00; post-reset values carry across midnight and expire next 09:00. | Migration tests; `test_optional_same_day_manual_ac_override_migrates_and_survives_restart_only_for_that_day`; `test_manual_ac_legacy_aliases_must_be_supplied_as_a_pair`; `test_legacy_ac_manual_override_uses_sydney_nine_to_nine_assessment_day`; `test_invalid_migration_snapshot_fails_before_runtime_or_sample_fallback`. | Offline verified by the 09:00 pre/post-reset and restart regression. Existing live values were not re-imported. |
| Restart | Persisted internal state is loaded; application restarts disarmed and does not replay an old force intent. | `test_first_start_migrates_settings_once_and_restart_never_restores_authority`, `test_notification_dedupe_survives_app_restart`, and `test_ev_mqtt_report_restarts_without_kwh_entity_or_counter_reset`. | Offline verified. |
| Uninstall: observe-only, never-published app | TYN creates no HA helpers, scripts, automations, or dashboard registrations. No external control action is needed for passive removal. | App-owned storage/package inventory; default no-gateway/no-publication tests. | No live Supervisor uninstall was performed. Supervisor removal behavior for its private `/data` directory is not claimed. |
| Uninstall after optional commissioned MQTT reporting | Stop producer; withdraw only verified TYN-owned retained discovery configuration; verify no discovery ghosts after broker reconnect; preserve any pre-existing EV Integration entity/statistic/history; then uninstall. | MQTT runtime/restart tests cover non-retained expiring state and no counter reset, not retained-topic withdrawal through real broker reconnect. | **Not yet verified end to end.** Supervisor discovery cleanup alone does not clear retained broker discovery. Treat as a commissioning/removal gate, not one-click cleanup. |
| Single authority / legacy cutover | TYN is default observe-only. Separate handover requires legacy writer stopped, authority ownership established, SAFE/readback verified, and explicit commissioning/arming. Legacy MQTT producers are not duplicated. | Independent-safety/native qualification tests and `COMMISSIONING_GATES.md`. | Offline fake-gateway coverage only. Actual device readback, SPC117 behavior and sole-owner production cutover remain physical gates. |
| Names and namespace | Store slug `tyn`; UI/catalog `TYN Power Controller`; project `Rain Pass Sky Green`; data path and MQTT namespace are TYN-specific. | Package config and namespace/manifest audit. | Offline checked; future install/upgrade from old `kairos` identity is a separate migration and is not performed here. |

## Legacy automations: all 32 individually accounted for

| Legacy automation | Candidate function | Evidence | Status / remaining boundary |
|---|---|---|---|
| `ac cooling hourly weather assessment` | AC weather/phase forecast in `forecaster.Forecast` | AC forecast tests; native lifecycle suite | Offline behavior ported; no live AC hardware action. |
| `ac cooling manual override latch` | Persisted cooling forecast override within the 09:00 assessment day | Sydney 09:00 assessment-day migration/restart tests | Offline verified; not physical AC authority. |
| `ac cooling meter phase` | AC meter phase assessment | AC forecast/runtime tests | Offline forecast path; live meter history not compared. |
| `ac evening continuation` | Evening continuation and schedule state | `test_configured_local_ac_schedule_and_manual_off_override` | Offline verified; local-time/DST production schedule not commissioned. |
| `ac forecast energy until next pv start` | AC energy forecast to PV boundary | AC forecast tests | Offline verified; device switching is out of scope. |
| `ac heating hourly weather assessment` | Heating weather and phase forecast | AC forecast tests | Offline forecast path; no physical AC action. |
| `ac heating manual override latch` | Persisted heating forecast override within the 09:00 assessment day | Sydney 09:00 assessment-day migration/restart tests | Offline verified; cleared at the next Sydney 09:00 reset. |
| `ac pv cycle boundary` | AC/PV cycle boundary calculation | Forecast boundary tests | Offline verified; exact live forecast parity remains unmeasured. |
| `energy ems cache confirmed amber event` | Confirmed paired Amber cache | Price rollover and input-quality suites | Offline verified; no unconfirmed pair authorizes action. |
| `energy ems clear manual dispatch on disarm` | Manual authority invalidation on disarm | Independent-safety/native qualification suite | Offline fake-gateway verified. |
| `energy ems exceptional reserve recovery watch` | Exceptional reserve recovery | Engine/executor/safety suites | Offline verified; actual battery response untested. |
| `energy ems settings transaction watchdog` | Settings transaction/recovery | Settings transaction tests | Offline verified; real HA storage fault untested. |
| `energy ems spike export soc cutoff latch` | Spike export cutoff and SOC floor | Price/engine and safety suites | Offline verified; thresholds remain user-configured. |
| `energy ems track confirmed non spike blocks` | Confirmed non-spike interval history | Price-pair and engine tests | Offline verified; confirmed prices only. |
| `energy ems unreleased force health watch` | Forced-mode health and SAFE reconciliation | Independent-heartbeat tests | Offline verified; physical watchdog/readback remains a commissioning gate. |
| `haeo cache one additional 5 minute plan cycle` | Brief cached-result grace for a confirmed cycle | Price rollover tests | Offline verified; stale authority is rejected. |
| `haeo dispatch heartbeat` | Independent 30-second safety heartbeat | `test_independent_safety`; opt-in long stress tests listed below | Offline verified if both long tests pass; no hardware watchdog claim. |
| `haeo enforce 10 minute manual mode expiry` | Manual dispatch expiry | Native qualification and safety suite | Offline verified; user must separately authorize commissioning. |
| `haeo off grid safety request` | Off-grid safety request | Independent-safety suite | Fake gateway only; actual island response untested. |
| `haeo optimisation health alert` | App health/advisory state | Dashboard/native lifecycle tests | Dashboard status covered; no real notification recipient invoked. |
| `haeo refresh soc glide inputs` | SOC reserve/glide input and guard | Engine/native input quality tests | Offline verified; stale actual SOC blocks unsafe action. |
| `haeo release control safely` | SAFE zero-export release | Independent-safety/native qualification tests | Fake readback verified; actual inverter transition order still commissioning-only. |
| `haeo scheduled backup soc` | Scheduled reserve policy | Policy migration, reserve schedule tests | Offline verified; exact live schedule not applied. |
| `energy forecast recalibrate 7 day base load` | Once-daily 7-day profile aggregation | Profile once-daily, preservation and throttle tests | Offline verified; actual Recorder query and live profile source were not re-run. |
| `energy forecast refresh independent load` | Independent load forecast refresh | Load forecast and forecast-provider tests | Offline verified; no parallel legacy MQTT producer in TYN. |
| `ev charging notifications` | Start/stop and >5-minute over-plan notice | EV notification allowlist/dedup/restart tests | Fake notification calls only; no real service/recipient. |
| `ev charging session tracking` | EV session start/stop and energy estimate | EV session integration tests | Offline synthetic feed; actual charger-meter accuracy unverified. |
| `ev charging signature persistence` | Session signature/dedup state | EV restart/dedup tests | Offline verified; no duplicate notifications under legacy ownership. |
| `ev plan expiry` | Plan expiry and reconciliation | EV plan lifecycle tests | Offline verified; does not control charger hardware. |
| `ev plan start time options` | Plan start-window options | EV plan/dashboard tests | Offline verified. |
| `pv forecast v1 collect and reset` | Raw/shaded adaptive PV learning | PV state/decay/overnight/midnight tests | Offline source parity path; captured live learned state is not embedded. |
| `pv forecast v1 refresh shadow output` | Legacy shadow forecast publication | Internal adjusted forecast/dashboard | No shadow topic is republished. Keep old producer while any legacy consumer remains; verify before cutover. |

## Legacy scripts: all 15 individually accounted for

| Legacy script | Candidate function | Evidence | Status / remaining boundary |
|---|---|---|---|
| `energy ems apply staged settings` | Dashboard settings validate/apply transaction | Settings transaction tests | Offline verified; no live service call. |
| `energy ems reset settings draft` | Clear settings draft | Dashboard/settings tests | Offline verified. |
| `energy ems restore settings snapshot` | Restore last committed settings | Transaction/restart tests | Offline verified. |
| `energy forecast build load` | Compose base + AC + EV + elevated load | Load forecast and elevated integration tests | Offline verified; old MQTT output is not produced. |
| `energy forecast publish` | Internal forecast refresh/display | Forecast/provider/dashboard tests | TYN does not publish old custom sensor topic. |
| `energy forecast register sensors` | Old HA sensor registration | Internal dashboard/state model | Intentionally no equivalent HA helper registration; check old consumers before retirement. |
| `energy forecast track elevated load` | Elevated-appliance detection, EWMA/decay/budget | Five `test_elevated.py` cases incl. runtime-to-forecast | Offline parity path; live recorder timing not compared. |
| `ev cancel plan` | Cancel staged EV plan | EV plan lifecycle tests | Offline verified; no charger command. |
| `ev commit plan` | Commit staged plan | EV plan and runtime tests | Offline verified. |
| `haeo execute plan` | Validated executor dispatch | Native bridge, readback and safety tests | Maps to executor, not PV adjustment; physical hardware untested. |
| `haeo publish battery guard inputs` | Former battery-guard publication | Vo/Va internal input and dashboard | No duplicate legacy publication; downstream consumers require cutover check. |
| `haeo register battery guard sensors` | Former guard sensor registration | Internal app state/dashboard | Intentionally app-owned; external consumer migration remains cutover check. |
| `pv forecast v1 collect` | Raw/shaded learner collection | PV collect/decay and historical fixture tests | Offline verified. |
| `pv forecast v1 publish` | Effective PV forecast | Time-aligned raw/effective timeline test | Internal only; no legacy MQTT duplicate. |
| `pv forecast v1 register sensor` | Old PV sensor registration | Internal dashboard/provider tests | Intentionally not recreated as HA helper. |

## Helpers, MQTT, settings and user paths

| Area | Accounted behavior | Evidence / result | Remaining boundary |
|---|---|---|---|
| 101 helper candidates | The exact identifier map is retained separately in the private owner inventory; the packaged audit is sanitized. Family totals are: EV 25, EMS/HAEO 49, AC 18, PV 6, load 3. Preferences and approved learning state import internally; transient authority/drafts/timers are not imported. | Migration validation/restart tests; 09:00 assessment-day AC test; source audit. | No external helpers are required after migration. Exact current HA helper state was not imported for this candidate. |
| Six legacy MQTT sensors | Logical topic roles and old consumer dependencies are described in the sanitized audit; exact identifiers are held separately in the private owner inventory. TYN consumes native upstream input and does not duplicate old outputs. | Source allowlist and fake-provider tests. | Keep old producers until legacy HAEO/dashboard consumers are retired and verified. |
| Settings/actions | User-facing controls cover spike and negative-import thresholds, normal sell cutoff, reserve/glide schedule, AC cutoff and schedule, EV charger amps/factor/energy-per-SOC, shading/adaptive switches, EV plan/session, manual dispatch and arm/disarm (capability-gated). | Settings validation/transaction, forecast/EV and independent-safety suites. | Actual controls remain disarmed by default; physical authority is not commissioned. |
| Display/diagnostics | Now/status, Next action/preview, Q1-Q4/deadlines, paired price and forecast timeline, AC/EV plan, settings, health/input ages, dispatch/readback and event audit. Raw P50 and adjusted PV align by timestamp. | Dashboard serializer and desktop/mobile synthetic render tests; 14 actual legacy views mapped in `UX_PARITY.md`. | Original Lovelace cards were parsed but their custom frontend components were not rendered; pixel equivalence not claimed. |
| User-accessible preference fields | `spike_threshold`, `negative_import_threshold`, `sell_cutoff.soc`, `reserve_blocks`/backup glide, `ac_cutoff_minutes`, `ac_schedule_rules`, `charger_a`, `ev_factor`, `kwh_per_soc`, plus PV `shading` and `adaptive`. Actions also include AC heating/cooling forecast toggles and overrides, EV plan stage/commit/cancel, and manual dispatch/arm/release when a commissioned capability is present. | Dashboard form/action allowlist and settings validation; `test_configured_local_ac_schedule_and_manual_off_override`, EV plan tests, `test_native_runtime_manual_timer_expires_back_to_automatic`, settings transaction suite. | No physical AC/EV control. Observe-only UI does not expose active command controls. Settings are not hidden HA helpers. |
| Retained entities/persons/garage/grid alert | Three garage automations, separate grid outage alert, two persons and upstream integration ownership stay outside TYN scope. | Inventory boundary documented. | Must remain enabled unless the owner separately changes them. |

## Two opt-in stress cases and package checks

| Check | Evidence | Result |
|---|---|---|
| 90-second CPU-bound planner stall | `test_independent_safety.LongSafetyStress.test_90s_cpu_bound_planner_stall` | Passed in the separately recorded 0.9.27 stress run; not rerun because heartbeat/safety code is unchanged. |
| 90-second synchronous planner I/O stall | `test_independent_safety.LongSafetyStress.test_90s_synchronous_planner_io_stall` | Passed in the separately recorded 0.9.27 stress run; not rerun because heartbeat/safety code is unchanged. |
| Routine regression suite | `python3 -B -m unittest discover -q` | 242 tests: 240 passed, 2 opt-in 90-second stress cases skipped in routine run. Both 0.9.27 opt-in long stress cases passed (180.067 s total); heartbeat code is unchanged in 0.9.29. The separately invoked 0.9.27 stress results are recorded in `CANDIDATE_EVIDENCE.md`. |
| Source archive integrity | `PACKAGE_MANIFEST.json`, `SHA256SUMS`, staged Docker COPY/import test | Final .29 archive checks every package file and its per-file SHA-256. |

## Real limitations and cutover gates

1. No live deployment, native production HAOS/Supervisor install, physical inverter, actual readback, SPC117 or N100 performance measurement was performed for 0.9.29.
2. Both long stress cases passed on unchanged 0.9.27 heartbeat/safety code; they were not rerun because the 0.9.28–0.9.29 deltas are limited to AC forecast-preference handling.
3. Real MQTT retained-topic withdrawal plus reconnect/ghost check is not covered, so commissioned removal must follow `COMMISSIONING_GATES.md` and be verified before uninstall.
4. Real HA Energy Integration entity/statistic/Recorder continuity and actual EV meter calibration remain unverified. Existing user Integration history must be preserved; TYN does not create/delete it.
5. Actual notification recipient/service, live legacy consumer inventory, all 14 legacy custom card renderings and supervised rollback were not exercised.
6. No parity claim means physical AC/EV switching: TYN forecasts and plans those loads but does not control their hardware.
7. Keep all three garage automations, grid alert, persons and upstream integrations. Disable/remove the legacy energy controller only during a separately authorized single-owner cutover after its MQTT consumers are checked.
