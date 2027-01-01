import unittest
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from engine import (GridLoadObligation, Intent, Plant, Slot,
                    _best_future_fit_after_q4_allocation,
                    _economic_sale_allocation, _q4_slot_allocations,
                    _release_pv, simulate, vo, va)
from types import SimpleNamespace
from test_support import (equal_energy_delta, find_cycle_boundaries,
                          scheduled_value, selected_value, issued_fit_value)


SYD = ZoneInfo("Australia/Sydney")
T0 = datetime(2026, 12, 29, 12, 0, tzinfo=SYD)


def plant(**overrides):
    values = dict(capacity_kwh=20, soc_kwh=15, reserve_kwh=5,
                  charge_kw=12, discharge_kw=12, pcs_kw=12,
                  site_import_kw=12, eta_charge=1, eta_discharge=1)
    values.update(overrides)
    return Plant(**values)


def load_reserved_fixture(*, future_import=22.6, later_fits=(50.0, 50.0),
                          future_import_fresh=True, wear=2.0,
                          cutoff=15.0):
    """Vo fixture with the requested Q2/Q4 and a separate load reserve."""
    p = plant(capacity_kwh=31.2, soc_kwh=25.27, reserve_kwh=4.68,
              eta_discharge=.8514, eta_charge=.98,
              eta_grid_charge=.94 * .98, wear_c_kwh=wear,
              normal_sell_cutoff_pct=cutoff)
    slots = [Slot(T0, 60, 0, 0, 100, 65.5, True, firm_load_kw=0)]
    per_hour_load = 14.18 * p.eta_discharge / 14
    for i in range(14):
        slots.append(Slot(T0 + timedelta(hours=i + 1), 60, 0,
                          per_hour_load, future_import, later_fits[0], True,
                          firm_load_kw=0, price_fresh=future_import_fresh))
    # Next PV cycle needs 0.45 stored kWh; the extra interval has no PV, so it
    # cannot silently refill the released inventory.
    slots.append(Slot(T0 + timedelta(hours=15), 60, 0,
                      .45 * p.eta_discharge, future_import,
                      later_fits[-1], True, firm_load_kw=0,
                      price_fresh=future_import_fresh))
    slots.append(Slot(T0 + timedelta(hours=16), 60, 0, 0,
                      future_import, later_fits[-1], True,
                      firm_load_kw=0, price_fresh=future_import_fresh))
    return p, slots


class EngineAcceptance(unittest.TestCase):
    def test_joint_flow_reassigns_best_slot_to_load_when_q4_floor_binds(self):
        later = T0 + timedelta(minutes=5)
        load_at = T0 + timedelta(minutes=10)
        slots = [Slot(T0, 5, 0, 0, 100, 60, True),
                 Slot(later, 5, 0, 0, 100, 35, True),
                 Slot(load_at, 5, 0, 0, 20, 20, True)]
        plan = SimpleNamespace(
            q4_slot_capacity_kwh=((T0, 1.0), (later, 1.0)),
            q4_availability=SimpleNamespace(kwh=1.0),
            q4_deadline=T0 + timedelta(minutes=15),
            q4_next_cycle_saleable_kwh=1.0, q2_saleable_kwh=1.0,
            q2_availability=SimpleNamespace(deadline=T0 + timedelta(minutes=15)),
            q2_replacement_obligation=None,
            load_reserved_obligation=GridLoadObligation(
                1.0, 1.0, load_at, load_at, ((load_at, 1.0),)))
        allocated = _economic_sale_allocation(plant(capacity_kwh=2, soc_kwh=2,
                                                     reserve_kwh=0,
                                                     normal_sell_cutoff_pct=0),
                                              slots, plan, 0, 5)
        # Q4 at 60c plus load replacement at 35c fails the 30c net hurdle.
        # Reassigning the 60c slot to load earns 40c there and leaves 35c Q4.
        self.assertEqual(allocated["load_reserved"], {T0: 1.0})
        self.assertEqual(allocated["q4"], {later: 1.0})
        joint_value = 40.0 * allocated["load_reserved"][T0] + 35.0 * allocated["q4"][later]
        self.assertAlmostEqual(joint_value, 75.0)

    def test_load_replacement_cost_selects_cheapest_rationable_block(self):
        first = T0 + timedelta(minutes=5)
        last = T0 + timedelta(minutes=10)
        later_sale = T0 + timedelta(minutes=5)
        p = plant(capacity_kwh=2, soc_kwh=2, reserve_kwh=0,
                  normal_sell_cutoff_pct=0, eta_discharge=1)

        def allocation(import_prices):
            slots = [Slot(T0, 5, 0, 0, 100, 55, True),
                     Slot(first, 5, 0, 0, import_prices[0], 55, True),
                     Slot(last, 5, 0, 0, import_prices[1], 55, True)]
            obligation = GridLoadObligation(
                2, 2, first, last, ((first, 1), (last, 1)))
            plan = SimpleNamespace(
                q4_slot_capacity_kwh=((T0, 1), (later_sale, 1)),
                q4_availability=SimpleNamespace(kwh=0),
                q4_deadline=last, q4_next_cycle_saleable_kwh=0,
                q2_saleable_kwh=0,
                q2_availability=SimpleNamespace(deadline=last),
                q2_replacement_obligation=None,
                load_reserved_obligation=obligation)
            return _economic_sale_allocation(p, slots, plan, 0, 5)

        # Selling one kWh can use grid for either load block and retain ESS
        # for the other, so it chooses the cheaper direct-support event.
        forward = allocation((70, 10))
        self.assertAlmostEqual(forward["load_reserved"].get(T0, 0), 1)
        # The opposite chronology is equally feasible through ESS rationing.
        reverse = allocation((10, 70))
        self.assertAlmostEqual(reverse["load_reserved"].get(T0, 0), 1)

    def test_va_emits_ration_for_cheap_current_load_before_expensive_load(self):
        p = plant(capacity_kwh=2, soc_kwh=1, reserve_kwh=0,
                  normal_sell_cutoff_pct=0)
        slots = [Slot(T0, 60, 0, 1, 10, 5, True),
                 Slot(T0 + timedelta(hours=1), 60, 0, 1, 70, 5, True)]
        empty = SimpleNamespace(kwh=0, deadline=None, cumulative_kwh=())
        plan = SimpleNamespace(
            issues=(), q1_firm_need=empty, q2_availability=empty,
            q2_saleable_kwh=0, q4_availability=empty,
            q4_next_cycle_saleable_kwh=0, q4_deadline=None,
            q4_slot_capacity_kwh=(), q2_replacement_obligation=None,
            load_reserved_obligation=None, flows=())
        decision = va(p, slots, plan)
        self.assertEqual(decision.intent, Intent.RATION_ESS)
        self.assertAlmostEqual(decision.quantity_kwh, 1)
        self.assertAlmostEqual(decision.grid_kw, -1)
        self.assertEqual(decision.ess_kw, 0)
        self.assertEqual(decision.reason_code, "chronological_grid_to_load_ration")
        # Applying that limit transfers the battery kWh to the dearer interval.
        first = simulate(Plant(**{**p.__dict__, "discharge_kw": decision.ess_kw}), slots[0])
        second = simulate(p, slots[1], soc_kwh=first.soc_end_kwh)
        self.assertAlmostEqual(first.grid_to_load_kwh, 1)
        self.assertAlmostEqual(second.ess_to_load_kwh, 1)
        self.assertAlmostEqual(second.soc_end_kwh, 0)

    def test_va_does_not_ration_dear_current_load_for_cheaper_later_load(self):
        p = plant(capacity_kwh=2, soc_kwh=1, reserve_kwh=0,
                  normal_sell_cutoff_pct=0)
        slots = [Slot(T0, 60, 0, 1, 70, 5, True),
                 Slot(T0 + timedelta(hours=1), 60, 0, 1, 10, 5, True)]
        empty = SimpleNamespace(kwh=0, deadline=None, cumulative_kwh=())
        plan = SimpleNamespace(
            issues=(), q1_firm_need=empty, q2_availability=empty,
            q2_saleable_kwh=0, q4_availability=empty,
            q4_next_cycle_saleable_kwh=0, q4_deadline=None,
            q4_slot_capacity_kwh=(), q2_replacement_obligation=None,
            load_reserved_obligation=None, flows=())
        self.assertEqual(va(p, slots, plan).intent, Intent.SELF_CONSUME)

    def test_va_ration_respects_known_later_glide_floor(self):
        p = plant(capacity_kwh=2, soc_kwh=1, reserve_kwh=0,
                  normal_sell_cutoff_pct=0)
        slots = [Slot(T0, 60, 0, 1, 10, 5, True, reserve_kwh=0),
                 Slot(T0 + timedelta(hours=1), 60, 0, 1, 70, 5, True,
                      reserve_kwh=1.5)]
        empty = SimpleNamespace(kwh=0, deadline=None, cumulative_kwh=())
        plan = SimpleNamespace(
            issues=(), q1_firm_need=empty, q2_availability=empty,
            q2_saleable_kwh=0, q4_availability=empty,
            q4_next_cycle_saleable_kwh=0, q4_deadline=None,
            q4_slot_capacity_kwh=(), q2_replacement_obligation=None,
            load_reserved_obligation=None, flows=())
        self.assertEqual(va(p, slots, plan).intent, Intent.SELF_CONSUME)

    def test_q1_rations_cheap_current_grid_load_to_preserve_ess_for_dear_firm_load(self):
        p = plant(capacity_kwh=2, soc_kwh=1, reserve_kwh=0,
                  normal_sell_cutoff_pct=100, charge_kw=12,
                  discharge_kw=12, eta_charge=1, eta_discharge=1,
                  wear_c_kwh=0)
        slots = [Slot(T0, 60, 0, 1, 10, 5, True, firm_load_kw=1),
                 Slot(T0 + timedelta(hours=1), 60, 0, 1, 70, 5, True,
                      firm_load_kw=1)]
        plan = vo(p, slots, next_pv_start=2, next_pv_end=2)
        self.assertGreater(plan.q1_firm_need.kwh, 0)
        decision = va(p, slots, plan)
        self.assertEqual(decision.intent, Intent.RATION_ESS)
        self.assertEqual(decision.reason_code, "chronological_grid_to_load_ration")
        self.assertAlmostEqual(decision.grid_kw, -1)
        self.assertEqual(decision.ess_kw, 0)

        first = simulate(Plant(**{**p.__dict__, "discharge_kw": 0}), slots[0])
        second = simulate(p, slots[1], soc_kwh=first.soc_end_kwh)
        self.assertAlmostEqual(first.grid_to_load_kwh, 1)
        self.assertAlmostEqual(first.grid_to_ess_kwh, 0)
        self.assertAlmostEqual(second.ess_to_load_kwh, 1)
        self.assertAlmostEqual(second.soc_end_kwh, 0)
        baseline_first = simulate(p, slots[0])
        baseline_second = simulate(p, slots[1], soc_kwh=baseline_first.soc_end_kwh)
        self.assertAlmostEqual(baseline_second.grid_to_load_kwh, 1)
        self.assertAlmostEqual(70 - 10, 60)

    def test_q1_does_not_ration_dear_current_load_for_cheap_later_load(self):
        p = plant(capacity_kwh=2, soc_kwh=1, reserve_kwh=0,
                  normal_sell_cutoff_pct=0, charge_kw=0,
                  discharge_kw=12, eta_charge=1, eta_discharge=1,
                  wear_c_kwh=0)
        slots = [Slot(T0, 60, 0, 1, 70, 5, True, firm_load_kw=1),
                 Slot(T0 + timedelta(hours=1), 60, 0, 1, 10, 5, True,
                      firm_load_kw=1)]
        plan = vo(p, slots, next_pv_start=2, next_pv_end=2)
        self.assertGreater(plan.q1_firm_need.kwh, 0)
        self.assertEqual(va(p, slots, plan).intent, Intent.SELF_CONSUME)

    def test_q1_ration_preserves_operational_reserve(self):
        p = plant(capacity_kwh=2, soc_kwh=1, reserve_kwh=1,
                  normal_sell_cutoff_pct=0, charge_kw=0,
                  discharge_kw=12, eta_charge=1, eta_discharge=1,
                  wear_c_kwh=0)
        slots = [Slot(T0, 60, 0, 1, 10, 5, True, firm_load_kw=1),
                 Slot(T0 + timedelta(hours=1), 60, 0, 1, 70, 5, True,
                      firm_load_kw=1)]
        plan = vo(p, slots, next_pv_start=2, next_pv_end=2)
        self.assertGreater(plan.q1_firm_need.kwh, 0)
        self.assertEqual(va(p, slots, plan).intent, Intent.SELF_CONSUME)

    def test_shared_allocator_keeps_current_inside_full_five_kwh_volume(self):
        later = T0 + timedelta(minutes=5)
        capacity = 10 * 5 / 60
        slots = [Slot(T0, 5, 0, 0, 100, 65, True),
                 Slot(later, 5, 0, 0, 22.6, 70, True),
                 Slot(T0 + timedelta(hours=1), 5, 0, 0, 22.6, 50, True)]
        obligation = GridLoadObligation(
            5, 5, T0 + timedelta(hours=1), T0 + timedelta(hours=1),
            ((T0 + timedelta(hours=1), 5),))
        plan = SimpleNamespace(
            q4_slot_capacity_kwh=((T0, capacity), (later, capacity)),
            q4_availability=SimpleNamespace(kwh=0), q4_deadline=T0 + timedelta(minutes=10),
            q4_next_cycle_saleable_kwh=0, q2_saleable_kwh=0,
            q2_availability=SimpleNamespace(deadline=T0 + timedelta(minutes=10)),
            q2_replacement_obligation=None, load_reserved_obligation=obligation)
        allocated = _economic_sale_allocation(plant(), slots, plan, 0, 5)
        self.assertAlmostEqual(allocated["load_reserved"][later], capacity)
        self.assertAlmostEqual(allocated["load_reserved"][T0], capacity)

    def test_shared_allocator_waits_when_one_later_slot_covers_small_volume(self):
        later = T0 + timedelta(minutes=5)
        capacity = 10 * 5 / 60
        slots = [Slot(T0, 5, 0, 0, 100, 65, True),
                 Slot(later, 5, 0, 0, 22.6, 70, True),
                 Slot(T0 + timedelta(hours=1), 5, 0, 0, 22.6, 50, True)]
        obligation = GridLoadObligation(
            .5, .5, T0 + timedelta(hours=1), T0 + timedelta(hours=1),
            ((T0 + timedelta(hours=1), .5),))
        plan = SimpleNamespace(
            q4_slot_capacity_kwh=((T0, capacity), (later, capacity)),
            q4_availability=SimpleNamespace(kwh=0), q4_deadline=T0 + timedelta(minutes=10),
            q4_next_cycle_saleable_kwh=0, q2_saleable_kwh=0,
            q2_availability=SimpleNamespace(deadline=T0 + timedelta(minutes=10)),
            q2_replacement_obligation=None, load_reserved_obligation=obligation)
        allocated = _economic_sale_allocation(plant(), slots, plan, 0, 5)
        self.assertAlmostEqual(allocated["load_reserved"].get(later, 0), .5)
        self.assertEqual(allocated["load_reserved"].get(T0, 0), 0)

    def test_load_reserved_inventory_can_sell_with_later_direct_grid_support(self):
        p, slots = load_reserved_fixture()
        plan = vo(p, slots, next_pv_start=15, next_pv_end=17)
        self.assertAlmostEqual(plan.q2_saleable_kwh, 6.41, places=6)
        self.assertAlmostEqual(plan.q4_next_cycle_saleable_kwh, 4.85, places=6)
        self.assertIsNotNone(plan.load_reserved_obligation)
        self.assertAlmostEqual(plan.load_reserved_obligation.stored_kwh,
                               14.18, places=6)
        decision = va(p, slots, plan)
        self.assertEqual(decision.intent, Intent.SELL)
        self.assertEqual(decision.reason_code,
                         "load_reserved_direct_grid_replacement")
        # Joint allocation sends Q4 to the future slots and combines current
        # Q2 with the load-reserved tranche under the common 10 kW cap.
        self.assertAlmostEqual(decision.load_reserved_stored_kwh,
                               10 / p.eta_discharge, places=6)
        self.assertAlmostEqual(decision.grid_kw, 10.0, places=6)
        ratio = (plan.load_reserved_obligation.grid_load_kwh /
                 plan.load_reserved_obligation.stored_kwh)
        replacement_cost = (decision.load_reserved_stored_kwh * ratio *
                            22.6 / 100)
        exported_load_kwh = decision.load_reserved_stored_kwh * p.eta_discharge
        net_margin = (slots[0].fit_c_kwh - 22.6 * ratio / p.eta_discharge)
        self.assertAlmostEqual(replacement_cost, 2.26, places=6)
        self.assertAlmostEqual(exported_load_kwh, 10.0, places=6)
        self.assertAlmostEqual(net_margin, 42.9, places=6)
        self.assertGreaterEqual(net_margin, p.q2_min_net_arbitrage_margin_c_kwh)
        self.assertGreater(decision.load_reserved_stored_kwh, 0)

    def test_load_reserved_candidate_rejects_less_than_30c_net_margin(self):
        p, slots = load_reserved_fixture(future_import=40.0)
        plan = vo(p, slots, next_pv_start=15, next_pv_end=17)
        decision = va(p, slots, plan)
        # The ordinary Q4 sale remains eligible; the optional tranche is absent.
        self.assertEqual(decision.intent, Intent.SELL)
        self.assertIn(decision.reason_code, {"q4_best_supported_sell","q2_replacement_cost_positive"})
        self.assertAlmostEqual(decision.load_reserved_stored_kwh, 0.0)
        self.assertLessEqual(decision.grid_kw,p.export_kw+1e-9)

    def test_load_reserved_candidate_waits_for_unallocated_better_sale(self):
        later = T0 + timedelta(minutes=5)
        load_at = T0 + timedelta(minutes=10)
        slots = [Slot(T0, 5, 0, 0, 100, 65, True),
                 Slot(later, 5, 0, 0, 20, 80, True),
                 Slot(load_at, 5, 0, 0, 20, 50, True)]
        plan = SimpleNamespace(
            q4_slot_capacity_kwh=((T0, 1.0), (later, 1.0)),
            q4_availability=SimpleNamespace(kwh=0), q4_deadline=load_at,
            q4_next_cycle_saleable_kwh=0, q2_saleable_kwh=0,
            q2_availability=SimpleNamespace(deadline=load_at),
            q2_replacement_obligation=None,
            load_reserved_obligation=GridLoadObligation(
                .5, .5, load_at, load_at, ((load_at, .5),)))
        allocated = _economic_sale_allocation(
            plant(capacity_kwh=2, soc_kwh=1, reserve_kwh=0,
                  eta_discharge=1, normal_sell_cutoff_pct=0),
            slots, plan, 0, 5)
        self.assertEqual(allocated["load_reserved"].get(T0, 0), 0)
        self.assertAlmostEqual(allocated["load_reserved"].get(later, 0), .5)

    def test_load_reserved_candidate_rejects_missing_replacement_price(self):
        p, slots = load_reserved_fixture(future_import=None,
                                         future_import_fresh=False)
        plan = vo(p, slots, next_pv_start=15, next_pv_end=17)
        decision = va(p, slots, plan)
        self.assertEqual(decision.intent, Intent.SELL)
        self.assertEqual(decision.reason_code, "q4_best_supported_sell")
        self.assertEqual(decision.load_reserved_stored_kwh, 0.0)

    def test_q4_allocation_leaves_only_uncommitted_future_capacity_for_q2(self):
        later = T0 + timedelta(minutes=5)
        slots = [Slot(T0, 5, 0, 0, 20, 65, True),
                 Slot(later, 5, 0, 0, 20, 84, True)]
        # Q4 is 1.0 kWh. The better later slot can accept 0.833 kWh, so
        # only its 0.167 kWh residual remains a feasible Q2 alternative.
        capacities = ((T0, 10 * 5 / 60), (later, 10 * 5 / 60))
        allocated = _q4_slot_allocations(slots, capacities,
                                         T0 + timedelta(minutes=10), 1.0)
        self.assertAlmostEqual(allocated[later], 10 * 5 / 60)
        self.assertAlmostEqual(allocated[T0], 1 - 10 * 5 / 60)
        plan = type("Plan", (), {"q4_slot_capacity_kwh": capacities,
                                  "q4_deadline": T0 + timedelta(minutes=10)})()
        self.assertIsNone(_best_future_fit_after_q4_allocation(slots, plan, 1.0))

    def test_q4_shared_capacity_keeps_unallocated_higher_fit_for_q2(self):
        later = T0 + timedelta(minutes=5)
        slots = [Slot(T0, 5, 0, 0, 20, 65, True),
                 Slot(later, 5, 0, 0, 20, 84, True)]
        capacities = ((T0, 10 * 5 / 60), (later, 10 * 5 / 60))
        plan = type("Plan", (), {"q4_slot_capacity_kwh": capacities,
                                  "q4_deadline": T0 + timedelta(minutes=10)})()
        # A 0.3 kWh Q4 tranche leaves genuinely available future capacity;
        # the higher future FIT must continue to defer discretionary Q2.
        self.assertAlmostEqual(_q4_slot_allocations(
            slots, capacities, plan.q4_deadline, .3)[later], .3)
        self.assertEqual(_best_future_fit_after_q4_allocation(slots, plan, .3), 84)

    def test_below_reserve_start_does_not_fabricate_energy(self):
        p = plant(soc_kwh=3.12, reserve_kwh=4.68, capacity_kwh=31.2)
        idle = simulate(p, Slot(T0, 5, 0, 0))
        self.assertAlmostEqual(idle.soc_end_kwh, 3.12)

        charging = simulate(p, Slot(T0, 5, 2, 0))
        self.assertGreater(charging.soc_end_kwh, 3.12)
        self.assertLess(charging.soc_end_kwh, 4.68)

    def test_below_reserve_is_q1_need_not_invalid_input(self):
        p = plant(soc_kwh=3.12, reserve_kwh=4.68, capacity_kwh=31.2)
        slot = Slot(T0, 5, 0, 1, 20, 5, True)
        plan = vo(p, [slot], next_pv_start=1, next_pv_end=1)
        self.assertEqual(plan.issues, ())
        self.assertGreater(plan.q1_firm_need.kwh, 0)
        self.assertEqual(va(p, [slot], plan).intent, Intent.SELF_CONSUME)

    def test_release_pv_sells_only_currently_curtailed_pv(self):
        p = plant(soc_kwh=20, capacity_kwh=20, eta_pv_to_ac=.86,
                  stored_sale_floor_c_kwh=15,
                  curtailment_threshold_c_kwh=5)
        slots = [Slot(T0, 5, 4, .5, 25, 10, True),
                 Slot(T0 + timedelta(hours=12), 5, 1, .5, 25, 20),
                 Slot(T0 + timedelta(hours=13), 5, 0, 1, 25, 20)]
        plan = vo(p, slots, next_pv_start=1, next_pv_end=3)
        self.assertGreater(plan.flows[0].curtailed_pv_kwh, 0)
        decision = va(p, slots, plan)
        self.assertEqual(decision.intent, Intent.SELF_CONSUME)
        self.assertEqual(decision.grid_kw, 0)
        flow = simulate(p, slots[0], passive_pv_export=True,
                        pv_export_limit_kw=decision.export_limit_kw)
        self.assertGreater(flow.pv_to_export_kwh, 0)
        self.assertAlmostEqual(flow.ess_to_export_kwh, 0)
        self.assertAlmostEqual(flow.soc_end_kwh, p.soc_kwh)

    def test_release_pv_can_make_room_for_later_forecast_curtailment(self):
        p = plant(soc_kwh=18, capacity_kwh=20, eta_pv_to_ac=.86,
                  curtailment_threshold_c_kwh=5)
        slots = [Slot(T0, 5, 2, 0, 25, 15, True),
                 Slot(T0 + timedelta(minutes=5), 5, 4, 0, 25, 10),
                 Slot(T0 + timedelta(minutes=10), 5, 20, 0, 25, 10),
                 Slot(T0 + timedelta(hours=24), 60, 0, 40, 25, 5)]
        plan = vo(p, slots, next_pv_start=3, next_pv_end=4)
        self.assertAlmostEqual(plan.flows[0].curtailed_pv_kwh, 0)
        self.assertGreater(plan.flows[0].pv_to_ess_kwh, 0)
        self.assertGreater(plan.flows[2].curtailed_pv_kwh, 0)
        decision = _release_pv(p, slots, plan, floor=100)
        self.assertIsNotNone(decision)
        self.assertEqual(decision.intent, Intent.RELEASE_PV)

    def test_as_issued_vintage_does_not_hold_last_point_past_native_cadence(self):
        from datetime import timedelta
        snapshot = (T0, [T0], [19.0], "import-price-vintage", 300.0)
        self.assertEqual(selected_value(snapshot, T0)[0], 19.0)
        self.assertIsNone(selected_value(snapshot, T0 + timedelta(minutes=5))[0])

    def test_recorded_fit_vintage_uses_only_published_native_offsets(self):
        vintage = {"slot": T0, "points": [(0, 65.0), (5, 71.0), (35, 22.0)]}
        self.assertEqual(issued_fit_value(vintage, T0 + timedelta(minutes=4)), 65.0)
        self.assertEqual(issued_fit_value(vintage, T0 + timedelta(minutes=5)), 71.0)
        self.assertEqual(issued_fit_value(vintage, T0 + timedelta(minutes=34)), 71.0)
        self.assertEqual(issued_fit_value(vintage, T0 + timedelta(minutes=35)), 22.0)
        self.assertIsNone(issued_fit_value(vintage, T0 + timedelta(minutes=65)))

    def test_cycle_boundary_ignores_single_sunset_pv_blip(self):
        watts = [0.0, .0878, .0189, 0, .0003, 0, 0, .0059,
                 .0367, .1044, .3917, .5185, .3781, .4823, 0, 0]
        slots = [Slot(T0 + timedelta(minutes=5 * i), 5, pv, 0)
                 for i, pv in enumerate(watts)]
        start, end, complete = find_cycle_boundaries(slots)
        self.assertTrue(complete)
        self.assertEqual(start, 8)
        self.assertEqual(end, 14)

    def test_equal_energy_adjustment_credits_surplus_and_debits_deficit(self):
        # Match terminal energy with a nonnegative replacement-value proxy.
        self.assertAlmostEqual(equal_energy_delta(-1.0, 2.0, .20, .92), -.5652173913)
        self.assertAlmostEqual(equal_energy_delta(-1.0, -2.0, .20, .92), -1.4347826087)

    def test_signed_physical_balance_and_single_converter_direction(self):
        p = plant()
        s = Slot(T0, 5, 2, 1)
        f = simulate(p, s, grid_charge_kw=2)
        self.assertAlmostEqual(f.pv_to_load_kwh, 1 / 12)
        self.assertGreater(f.pv_to_ess_kwh, 0)
        self.assertGreater(f.grid_to_ess_kwh, 0)
        self.assertAlmostEqual(f.balance_error_kwh, 0)
        with self.assertRaises(ValueError):
            simulate(p, s, grid_charge_kw=1, export_request_kw=1)

    def test_pv_load_and_dc_charge_do_not_spend_pcs_ac_path(self):
        f = simulate(plant(pcs_kw=1), Slot(T0, 5, 3, 1))
        self.assertAlmostEqual(f.pv_to_load_kwh, 1 / 12)
        self.assertAlmostEqual(f.pv_to_ess_kwh, 2 / 12)

    def test_no_simultaneous_pv_charge_and_ess_discharge(self):
        f = simulate(plant(pcs_kw=1), Slot(T0, 5, 2, 2))
        self.assertAlmostEqual(f.pv_to_ess_kwh, 0)
        self.assertAlmostEqual(f.ess_to_load_kwh, 0)
        self.assertGreater(f.grid_to_load_kwh, 0)
        self.assertGreater(f.curtailed_pv_kwh, 0)

    def test_no_unnecessary_grid_charge(self):
        f = simulate(plant(), Slot(T0, 5, 2, 1))
        self.assertEqual(f.grid_to_ess_kwh, 0)

    def test_q4_partial_tomorrow_need(self):
        slots = [Slot(T0, 60, 2, 2), Slot(T0 + timedelta(hours=24), 60, 0, 4)]
        plan = vo(plant(), slots, next_pv_start=1, next_pv_end=2)
        self.assertAlmostEqual(plan.q2_saleable_kwh, 10)
        self.assertAlmostEqual(plan.q4_replacement_need_kwh, 4, places=6)
        self.assertAlmostEqual(plan.q4_next_cycle_saleable_kwh, 6, places=6)
        self.assertEqual(len(plan.q2_availability.cumulative_kwh), 1)
        self.assertEqual(len(plan.q3_availability.cumulative_kwh), 1)

    def test_q1_total_deadline_and_cumulative_curve_preserve_each_shortfall(self):
        p = plant(soc_kwh=5, reserve_kwh=5)
        slots = [Slot(T0, 5, 0, 2),
                 Slot(T0 + timedelta(minutes=5), 5, 2, 2),
                 Slot(T0 + timedelta(minutes=10), 5, 0, 2)]
        plan = vo(p, slots, next_pv_start=3, next_pv_end=3)
        q1 = plan.q1_firm_need
        self.assertAlmostEqual(q1.kwh, 1/3, places=6)
        self.assertEqual(q1.earliest, T0)
        self.assertEqual(q1.deadline, T0 + timedelta(minutes=15))
        self.assertEqual([at for at, _ in q1.cumulative_kwh],
                         [T0 + timedelta(minutes=5), T0 + timedelta(minutes=10),
                          T0 + timedelta(minutes=15)])
        self.assertAlmostEqual(q1.cumulative_kwh[0][1], 1/6, places=6)
        self.assertAlmostEqual(q1.cumulative_kwh[1][1], 1/6, places=6)
        self.assertAlmostEqual(q1.cumulative_kwh[2][1], 1/3, places=6)

    def test_va_checks_fit_through_last_incremental_q1_need(self):
        p = plant(soc_kwh=15, reserve_kwh=5, normal_sell_cutoff_pct=20,
                  eta_charge=1, eta_discharge=1, eta_grid_charge=1)
        slots = [Slot(T0, 5, 0, 0, 100, 65, True),
                 Slot(T0 + timedelta(minutes=5), 30, 0, 20, 30, 20, True),
                 Slot(T0 + timedelta(minutes=35), 30, 0, 20, 30, 80, True)]
        plan = vo(p, slots, next_pv_start=3, next_pv_end=3)
        self.assertAlmostEqual(plan.q1_firm_need.kwh, 10.0)
        self.assertEqual(plan.q1_firm_need.earliest, slots[1].start)
        self.assertEqual(plan.q1_firm_need.deadline, slots[2].start + timedelta(minutes=30))
        self.assertEqual(va(p, slots, plan).intent, Intent.SELF_CONSUME)

    def test_timestamped_reserve_glide_allows_future_floor_to_fall_without_lowering_now(self):
        p = plant(capacity_kwh=32.24, soc_kwh=6.319,
                  reserve_kwh=32.24*.15, eta_discharge=.993469,
                  eta_charge=.98, site_import_kw=12)
        start = datetime(2026, 12, 29, 21, 15, tzinfo=SYD)
        slots = []
        for i in range(123):
            at = start + timedelta(minutes=5*i)
            local_minutes = at.hour*60 + at.minute
            reserve_soc = (.15 if 21*60+15 <= local_minutes < 23*60 else
                           (.10 if local_minutes >= 23*60 or local_minutes < 5*60 else .05))
            slots.append(Slot(at, 5, 0, 2.874/10.25 + .0914,
                              reserve_kwh=reserve_soc*p.capacity_kwh,
                              current_interval=(i == 0)))
        plan = vo(p, slots, next_pv_start=len(slots), next_pv_end=None)
        self.assertEqual(sum(f.grid_to_load_kwh for f in plan.flows), 0)
        self.assertEqual(plan.q1_firm_need.kwh, 0)
        self.assertAlmostEqual(plan.flows[-1].soc_end_kwh,
                               p.soc_kwh - (2.874 + .0914*10.25)/p.eta_discharge,
                               places=5)
        self.assertGreaterEqual(plan.flows[-1].soc_end_kwh,
                                .05*p.capacity_kwh - 1e-8)

        # Hold the current reserve at 15% for every later row to reproduce
        # the old pinning behaviour; the same load then requires grid energy.
        pinned = [Slot(s.start, s.minutes, s.pv_kw, s.load_kw,
                       reserve_kwh=p.reserve_kwh,
                       current_interval=(i == 0)) for i, s in enumerate(slots)]
        pinned_plan = vo(p, pinned, next_pv_start=len(pinned), next_pv_end=None)
        self.assertGreater(sum(f.grid_to_load_kwh for f in pinned_plan.flows), 2.0)

    def test_current_floor_and_monotonically_increasing_future_floors_are_honoured(self):
        p = plant(capacity_kwh=20, soc_kwh=8.5, reserve_kwh=4,
                  eta_discharge=1)
        current = Slot(T0, 60, 0, 0, reserve_kwh=2,
                       current_interval=True)
        current_flow = simulate(p, current, export_request_kw=10)
        self.assertAlmostEqual(current_flow.ess_to_export_kwh, 4.5)
        self.assertAlmostEqual(current_flow.soc_end_kwh, 4.0)

        # A rising schedule is applied at each future timestamp; once below a
        # later floor, the kernel uses grid-to-load rather than discharging
        # through that floor or fabricating an SOC increase.
        p = plant(capacity_kwh=20, soc_kwh=8, reserve_kwh=2,
                  eta_discharge=1)
        rising = [Slot(T0, 60, 0, 2, reserve_kwh=2, current_interval=True),
                  Slot(T0 + timedelta(hours=1), 60, 0, 1, reserve_kwh=5,
                       current_interval=False),
                  Slot(T0 + timedelta(hours=2), 60, 0, 1, reserve_kwh=7,
                       current_interval=False)]
        flows = []
        soc = p.soc_kwh
        for slot in rising:
            f = simulate(p, slot, soc_kwh=soc)
            flows.append(f)
            soc = f.soc_end_kwh
        self.assertEqual(flows[0].grid_to_load_kwh, 0)
        self.assertEqual(flows[1].grid_to_load_kwh, 0)
        self.assertAlmostEqual(flows[1].soc_end_kwh, 5.0)
        self.assertAlmostEqual(flows[2].grid_to_load_kwh, 1.0)
        self.assertAlmostEqual(flows[2].soc_end_kwh, 5.0)

    def test_q1_zero_when_pv_and_ess_supply_load(self):
        p = plant(soc_kwh=10, reserve_kwh=5)
        slots = [Slot(T0, 5, 3, 2)]
        plan = vo(p, slots, next_pv_start=1, next_pv_end=1)
        self.assertEqual(plan.q1_firm_need.kwh, 0)

    def test_q3_counts_only_pv_left_after_capacity_and_rate(self):
        p = plant(soc_kwh=20, capacity_kwh=20)
        slots = [Slot(T0, 5, 3, 1)]
        plan = vo(p, slots, next_pv_start=1, next_pv_end=1)
        self.assertAlmostEqual(plan.q3_surplus_pv_kwh, 2 * 5 / 60)

    def test_grid_charge_and_residual_grid_load_do_not_discharge_ess(self):
        p = plant(soc_kwh=10, reserve_kwh=5, site_import_kw=3)
        f = simulate(p, Slot(T0, 5, 0, 4), grid_charge_kw=2)
        self.assertEqual(f.ess_to_load_kwh, 0)
        self.assertAlmostEqual(f.grid_to_load_kwh, 3 * 5 / 60)
        self.assertGreater(f.unmet_load_kwh, 0)
        self.assertEqual(f.grid_to_ess_kwh, 0)  # site import cap is already used by load
        self.assertEqual(f.balance_error_kwh, 0)

    def test_dc_and_ac_charge_losses_are_applied_once(self):
        p = plant(soc_kwh=10, eta_charge=.98, eta_grid_charge=.9212,
                  eta_discharge=.8514, eta_pv_to_ac=.86)
        f = simulate(p, Slot(T0, 5, 2, 1), grid_charge_kw=2)
        self.assertGreater(f.pv_to_ess_kwh, 0)
        self.assertGreater(f.grid_to_ess_kwh, 0)
        expected = 10 + f.pv_to_ess_kwh * .98 + f.grid_to_ess_kwh * .9212
        self.assertAlmostEqual(f.soc_end_kwh, expected)
        self.assertAlmostEqual(f.pv_to_load_kwh, 1 / 12)
        self.assertAlmostEqual(f.balance_error_kwh, 0)

    def test_export_trace_relates_pv_and_ess_to_signed_grid(self):
        p = plant(soc_kwh=15, eta_charge=.98, eta_grid_charge=.9212,
                  eta_discharge=.8514, eta_pv_to_ac=.86)
        f = simulate(p, Slot(T0, 5, 2, 1), export_request_kw=4)
        self.assertEqual(f.pv_to_ess_kwh, 0)
        self.assertEqual(f.grid_to_ess_kwh, 0)
        self.assertGreater(f.pv_to_export_kwh, 0)
        self.assertGreater(f.ess_to_export_kwh, 0)
        self.assertAlmostEqual(f.grid_export_kwh,
                               f.pv_to_export_kwh + f.ess_to_export_kwh)

    def test_one_signed_grid_flow_never_imports_and_exports_together(self):
        p = plant(soc_kwh=15, reserve_kwh=5, pcs_kw=12,
                  discharge_kw=12, eta_discharge=.95)
        f = simulate(p, Slot(T0, 5, 0, 20), export_request_kw=10)
        self.assertGreater(f.ess_to_load_kwh, 0)
        self.assertGreater(f.grid_to_load_kwh, 0)
        self.assertAlmostEqual(f.grid_export_kwh, 0)
        # When discharge can cover household demand, only the remaining
        # converter output is available for sale and the grid is net export.
        f2 = simulate(p, Slot(T0, 5, 0, 1), export_request_kw=10)
        self.assertAlmostEqual(f2.grid_to_load_kwh, 0)
        self.assertGreater(f2.ess_to_load_kwh, 0)
        self.assertGreater(f2.grid_export_kwh, 0)

    def test_valid_neutral_has_ten_kw_permission_not_export_command(self):
        neutral=plant(stored_sale_floor_c_kwh=8)
        d = va(neutral, [Slot(T0, 5, 0, 0, 20, 5, True)],
               vo(neutral, [Slot(T0, 5, 0, 0, 20, 5, True)],
                  next_pv_start=1, next_pv_end=1))
        self.assertEqual(d.intent, Intent.SELF_CONSUME)
        self.assertEqual(d.reason_code, "neutral_no_supported_economic_action")
        self.assertEqual((d.grid_kw, d.ess_kw, d.export_limit_kw), (0, 0, 10))

    def test_neutral_passively_exports_true_pv_surplus_without_ess_discharge(self):
        p = plant(soc_kwh=20, capacity_kwh=20, eta_pv_to_ac=1)
        slot = Slot(T0, 5, 3, 1, 20, 5, True)
        flow = simulate(p, slot, passive_pv_export=True,
                        pv_export_limit_kw=10)
        self.assertGreater(flow.pv_to_export_kwh, 0)
        self.assertEqual(flow.ess_to_export_kwh, 0)
        self.assertEqual(flow.ess_to_load_kwh, 0)
        self.assertEqual(flow.soc_end_kwh, p.soc_kwh)

    def test_passive_export_obeys_configured_curtailment_threshold_edges(self):
        for fit, expected in ((.99, 0.0), (1.00, 1.0/6), (1.01, 1.0/6)):
            p = plant(soc_kwh=20, capacity_kwh=20, eta_pv_to_ac=1,
                      curtailment_threshold_c_kwh=1.0)
            flow = simulate(p, Slot(T0, 5, 3, 1, 20, fit, True),
                            passive_pv_export=True, pv_export_limit_kw=10)
            self.assertAlmostEqual(flow.grid_export_kwh, expected)
            self.assertEqual(flow.ess_to_export_kwh, 0)
            self.assertEqual(flow.ess_to_load_kwh, 0)

    def test_invalid_input_fallback_has_zero_export_and_reason(self):
        p = plant(soc_kwh=20, capacity_kwh=20, eta_pv_to_ac=1)
        slot = Slot(T0, 5, 3, 1, 20, None, False)
        plan = vo(p, [slot], next_pv_start=1, next_pv_end=1)
        d = va(p, [slot], plan)
        self.assertEqual(d.intent, Intent.SAFE_FALLBACK)
        self.assertEqual(d.reason_code, "confirmed_price_missing")
        self.assertEqual(d.export_limit_kw, 0)
        flow = simulate(p, slot, passive_pv_export=True,
                        pv_export_limit_kw=d.export_limit_kw)
        self.assertEqual(flow.grid_export_kwh, 0)

    def test_neutral_deficit_discharges_only_for_house_load(self):
        p = plant(soc_kwh=15, eta_pv_to_ac=1, eta_discharge=1)
        flow = simulate(p, Slot(T0, 5, 0, 2, 20, 5, True),
                        passive_pv_export=True, pv_export_limit_kw=10)
        self.assertGreater(flow.ess_to_load_kwh, 0)
        self.assertEqual(flow.ess_to_export_kwh, 0)
        self.assertEqual(flow.grid_export_kwh, 0)

    def test_pv_release_never_uses_ess_to_fill_export_request(self):
        p = plant(soc_kwh=15, reserve_kwh=5, capacity_kwh=20,
                  eta_pv_to_ac=1, normal_sell_cutoff_pct=20)
        f = simulate(p, Slot(T0, 5, 2, 0), export_request_kw=10,
                     allow_ess_export=False)
        self.assertGreater(f.pv_to_export_kwh, 0)
        self.assertEqual(f.ess_to_export_kwh, 0)
        self.assertAlmostEqual(f.soc_end_kwh, p.soc_kwh)

    def test_deliberate_sell_respects_normal_sell_soc_cutoff(self):
        p = plant(soc_kwh=8.5, reserve_kwh=2, capacity_kwh=20,
                  eta_discharge=1, normal_sell_cutoff_pct=40)
        f = simulate(p, Slot(T0, 5, 0, 0), export_request_kw=10)
        self.assertGreater(f.ess_to_export_kwh, 0)
        self.assertGreaterEqual(f.soc_end_kwh, 8.0)

    def test_buy_only_when_losses_still_leave_advantage(self):
        p = plant(soc_kwh=5, reserve_kwh=5, eta_charge=.9,
                  eta_discharge=.9, wear_c_kwh=1)
        slots = [Slot(T0, 5, 0, 0, 10, 5, True),
                 Slot(T0 + timedelta(minutes=5), 5, 0, 4, 30, 5, True)]
        plan = vo(p, slots, next_pv_start=2, next_pv_end=2)
        dec = va(p, slots, plan)
        self.assertEqual(dec.intent, Intent.BUY)
        self.assertAlmostEqual(dec.quantity_kwh, plan.q1_firm_need.kwh)
        self.assertAlmostEqual(dec.ess_kw, dec.grid_kw * .9)

    def test_lossy_ineffective_buy_is_rejected(self):
        p = plant(soc_kwh=5, reserve_kwh=5, eta_charge=.9,
                  eta_discharge=.9, wear_c_kwh=1)
        slots = [Slot(T0, 5, 0, 0, 20, 5, True),
                 Slot(T0 + timedelta(minutes=5), 5, 0, 4, 21, 5, True)]
        plan = vo(p, slots, next_pv_start=2, next_pv_end=2)
        self.assertEqual(va(p, slots, plan).intent, Intent.SELF_CONSUME)

    def test_q4_zero_holds_even_at_high_fit_without_replacement_evidence(self):
        p = plant(soc_kwh=15, reserve_kwh=5)
        slots = [Slot(T0, 60, 0, 0, 60, 45, True),
                 Slot(T0 + timedelta(hours=24), 60, 0, 10, None, 5, True)]
        plan = vo(p, slots, next_pv_start=1, next_pv_end=2)
        self.assertEqual(plan.q4_next_cycle_saleable_kwh, 0)
        self.assertEqual(va(p, slots, plan).intent, Intent.SELF_CONSUME)

    def test_q4_zero_allows_sale_when_replacement_import_is_credible_and_cheaper(self):
        p = plant(soc_kwh=15, reserve_kwh=5)
        slots = [Slot(T0, 60, 0, 0, 100, 60, True),
                 Slot(T0 + timedelta(hours=24), 60, 0, 10, 30, 5, True)]
        plan = vo(p, slots, next_pv_start=1, next_pv_end=2)
        self.assertAlmostEqual(plan.q2_saleable_kwh, 10)
        self.assertEqual(plan.q4_next_cycle_saleable_kwh, 0)
        decision = va(p, slots, plan)
        self.assertEqual(decision.intent, Intent.SELL)
        self.assertGreater(decision.grid_kw, 0)

    def test_q4_zero_does_not_use_past_profile_to_claim_replacement_cost(self):
        p = plant(soc_kwh=15, reserve_kwh=5)
        slots = [Slot(T0, 60, 0, 0, 60, 45, True),
                 Slot(T0 + timedelta(hours=24), 60, 0, 10, 30, 5, True,
                      price_fresh=False)]
        plan = vo(p, slots, next_pv_start=1, next_pv_end=2)
        self.assertEqual(va(p, slots, plan).intent, Intent.SELF_CONSUME)

    def test_q1_can_sell_if_later_direct_grid_supply_is_causally_cheaper(self):
        p = plant(soc_kwh=15, reserve_kwh=5, normal_sell_cutoff_pct=20,
                  eta_charge=1, eta_discharge=1, eta_grid_charge=1)
        slots = [Slot(T0, 5, 0, 0, 100, 65, True),
                 Slot(T0 + timedelta(minutes=5), 60, 0, 20, 30, 20, True)]
        plan = vo(p, slots, next_pv_start=2, next_pv_end=2)
        self.assertGreater(plan.q1_firm_need.kwh, 0)
        self.assertEqual(plan.q2_saleable_kwh, 0)
        decision = va(p, slots, plan)
        self.assertEqual(decision.intent, Intent.SELL)
        self.assertEqual(decision.reason_code, "q1_profitable_direct_grid_replacement")
        self.assertLessEqual(decision.ess_kw * slots[0].hours / p.eta_discharge,
                             p.soc_kwh - p.capacity_kwh * .20 + 1e-9)

    def test_q2_replacement_obligation_opens_direct_grid_support_sale(self):
        p = plant(soc_kwh=5.35, reserve_kwh=5, capacity_kwh=20,
                  eta_charge=1, eta_discharge=.9, normal_sell_cutoff_pct=20)
        slots = [Slot(T0, 5, 0, 0, 100, 65, True),
                 Slot(T0 + timedelta(minutes=5), 5, 0, 3.78, 20, 10, True)]
        plan = vo(p, slots, next_pv_start=1, next_pv_end=2)
        self.assertIsNotNone(plan.q2_replacement_obligation)
        obligation = plan.q2_replacement_obligation
        self.assertAlmostEqual(obligation.stored_kwh, .35, places=6)
        self.assertAlmostEqual(obligation.grid_load_kwh, .315, places=6)
        self.assertEqual(obligation.earliest, slots[1].start)
        self.assertEqual(obligation.deadline, slots[1].start)
        decision = va(p, slots, plan)
        self.assertEqual(decision.intent, Intent.SELL)
        self.assertEqual(decision.reason_code, "q2_replacement_cost_positive")
        self.assertAlmostEqual(decision.quantity_kwh, .315, places=6)
        self.assertGreaterEqual(p.q2_min_net_arbitrage_margin_c_kwh, 30.0)

    def test_q2_arbitrage_margin_30c_boundary_includes_efficiency_and_wear(self):
        kwargs = dict(soc_kwh=5.35, reserve_kwh=5, capacity_kwh=20,
                      eta_charge=1, eta_discharge=.9, wear_c_kwh=5,
                      normal_sell_cutoff_pct=20)
        slots_below = [Slot(T0, 5, 0, 0, 100, 49.999, True),
                       Slot(T0 + timedelta(minutes=5), 5, 0, 3.78, 20, 10, True)]
        below = plant(**kwargs)
        self.assertEqual(va(below, slots_below,
                            vo(below, slots_below, next_pv_start=1,
                               next_pv_end=2)).intent, Intent.SELF_CONSUME)
        slots_at = [Slot(T0, 5, 0, 0, 100, 50.0, True),
                    Slot(T0 + timedelta(minutes=5), 5, 0, 3.78, 20, 10, True)]
        at = plant(**kwargs)
        plan = vo(at, slots_at, next_pv_start=1, next_pv_end=2)
        self.assertEqual(va(at, slots_at, plan).intent, Intent.SELL)

    def test_q2_replacement_rejects_missing_future_import_price(self):
        p = plant(soc_kwh=5.35, reserve_kwh=5, capacity_kwh=20,
                  eta_charge=1, eta_discharge=.9)
        slots = [Slot(T0, 5, 0, 0, 100, 65, True),
                 Slot(T0 + timedelta(minutes=5), 5, 0, 3.78, None, 10, True,
                      price_fresh=False)]
        plan = vo(p, slots, next_pv_start=1, next_pv_end=2)
        self.assertIsNotNone(plan.q2_replacement_obligation)
        self.assertEqual(va(p, slots, plan).intent, Intent.SELF_CONSUME)

    def test_q2_replacement_sale_respects_current_export_capacity(self):
        p = plant(soc_kwh=5.35, reserve_kwh=5, capacity_kwh=20,
                  eta_charge=1, eta_discharge=.9, pcs_kw=3, export_kw=3)
        slots = [Slot(T0, 5, 0, 0, 100, 80, True),
                 Slot(T0 + timedelta(minutes=5), 5, 0, 3.78, 20, 10, True)]
        plan = vo(p, slots, next_pv_start=1, next_pv_end=2)
        decision = va(p, slots, plan)
        self.assertEqual(decision.intent, Intent.SELL)
        self.assertLessEqual(decision.grid_kw, 3.0 + 1e-9)
        self.assertLessEqual(decision.quantity_kwh, .25 + 1e-9)

    def test_q1_holds_when_direct_grid_replacement_costs_more(self):
        p = plant(soc_kwh=15, reserve_kwh=5, normal_sell_cutoff_pct=20,
                  eta_charge=1, eta_discharge=1, eta_grid_charge=1)
        slots = [Slot(T0, 5, 0, 0, 100, 10, True),
                 Slot(T0 + timedelta(minutes=5), 60, 0, 20, 30, 20, True)]
        plan = vo(p, slots, next_pv_start=2, next_pv_end=2)
        self.assertGreater(plan.q1_firm_need.kwh, 0)
        self.assertEqual(va(p, slots, plan).intent, Intent.SELF_CONSUME)

    def test_wait_for_later_better_fit(self):
        slots = [Slot(T0, 5, 0, 0, 20, 6, True),
                 Slot(T0 + timedelta(minutes=5), 5, 0, 0, 20, 10, True)]
        high_capacity=plant(pcs_kw=120,discharge_kw=120,export_kw=120)
        plan = vo(high_capacity, slots, next_pv_start=2, next_pv_end=2)
        dec = va(high_capacity, slots, plan)
        self.assertEqual(dec.intent, Intent.SELF_CONSUME)

    def test_sale_uses_q4_and_full_rate_cap(self):
        slots = [Slot(T0, 5, 0, 0, 20, 10, True),
                 Slot(T0 + timedelta(minutes=5), 5, 0, 0, 20, 8, True),
                 Slot(T0 + timedelta(hours=24), 60, 1, 0, 20, 8, True)]
        plan = vo(plant(), slots, next_pv_start=2, next_pv_end=3)
        dec = va(plant(), slots, plan)
        self.assertEqual(dec.intent, Intent.SELL)
        self.assertAlmostEqual(dec.quantity_kwh, 10 * 5 / 60)

    def test_sale_waits_when_later_fit_coverage_is_missing(self):
        p = plant()
        slots = [Slot(T0, 5, 0, 0, 20, 12, True),
                 Slot(T0 + timedelta(minutes=5), 5, 0, 0, 20, None, False),
                 Slot(T0 + timedelta(hours=24), 60, 1, 0, 20, 5, True)]
        plan = vo(p, slots, next_pv_start=2, next_pv_end=3)
        self.assertEqual(va(p, slots, plan).intent, Intent.SELF_CONSUME)

    def test_q4_sale_ranking_ignores_prices_after_next_pv_reset(self):
        p = plant(soc_kwh=15, reserve_kwh=5)
        slots = [Slot(T0, 5, 0, 0, 20, 8, True),
                 Slot(T0 + timedelta(hours=12), 60, 0, 0, 20, 6, True),
                 Slot(T0 + timedelta(hours=13), 60, 2, 0, 20, 6, True),
                 Slot(T0 + timedelta(hours=24), 60, 0, 0, 20, 20, True)]
        plan = vo(p, slots, next_pv_start=2, next_pv_end=3)
        self.assertGreater(plan.q4_next_cycle_saleable_kwh, 0)
        self.assertLess(plan.q4_deadline, slots[3].start)
        self.assertEqual(va(p, slots, plan).intent, Intent.SELL)

    def _q4_recovery_plan(self, *, soc=12, reserve=2, cutoff=75,
                          pv_load=(), complete=True):
        p=plant(capacity_kwh=20,soc_kwh=soc,reserve_kwh=reserve,
                normal_sell_cutoff_pct=cutoff,charge_kw=8,eta_charge=.95,
                eta_pv_to_ac=1.0)
        slots=[Slot(T0,60,0,0,30,10,True)]
        for pv,load in pv_load:
            slots.append(Slot(T0+timedelta(hours=len(slots)),60,pv,load,30,10,True,
                              reserve_kwh=reserve))
        return p,vo(p,slots,next_pv_start=1,
                    next_pv_end=len(slots) if complete else None)

    def test_q4_recovery_target_shortfall_is_positive_zero_or_negative_clamped(self):
        # Starting at dawn reserve 2 kWh, net PV can reach 13 kWh against a
        # 16 kWh cutoff+5 target. Three kWh remain required; Q4 is Q2 minus it.
        p,positive=self._q4_recovery_plan(pv_load=[(3,1.17)]*6)
        self.assertTrue(positive.q4_recovery_available)
        self.assertAlmostEqual(positive.q4_replacement_need_kwh,3.57,places=1)
        self.assertAlmostEqual(positive.q4_next_cycle_saleable_kwh,
                               max(0,positive.q2_saleable_kwh-positive.q4_replacement_need_kwh),places=6)
        # No solar refill leaves a shortfall larger than Q2, resolved to zero.
        _,zero=self._q4_recovery_plan(soc=6,reserve=1,cutoff=75,
                                      pv_load=[(1.7543859649,0)]*6)
        self.assertTrue(zero.q4_recovery_available)
        self.assertEqual(zero.q4_next_cycle_saleable_kwh,0.0)
        # A strong forecast exceeds the target: negative mathematical shortfall
        # clamps to zero and the full Q2 remains qualified, never additive.
        _,negative=self._q4_recovery_plan(pv_load=[(5,0)]*6)
        self.assertTrue(negative.q4_recovery_available)
        self.assertAlmostEqual(negative.q4_next_cycle_saleable_kwh,
                               negative.q2_saleable_kwh,places=6)
        self.assertLessEqual(negative.q4_next_cycle_saleable_kwh,
                             negative.q2_saleable_kwh)

    def test_q4_dynamic_cutoff_and_insufficient_forecast_are_distinct(self):
        pv=[(2.2,1.0)]*6
        _,lower=self._q4_recovery_plan(cutoff=20,pv_load=pv)
        _,higher=self._q4_recovery_plan(cutoff=75,pv_load=pv)
        self.assertGreater(lower.q4_next_cycle_saleable_kwh,
                           higher.q4_next_cycle_saleable_kwh)
        _,unavailable=self._q4_recovery_plan(cutoff=75,pv_load=pv,complete=False)
        self.assertFalse(unavailable.q4_recovery_available)
        self.assertIsNone(unavailable.q4_deadline)
        self.assertGreater(unavailable.q2_saleable_kwh,0)
        self.assertEqual(unavailable.issues,())
        # Existing measured load and PV questions remain valid when Q4's
        # tomorrow horizon is incomplete.
        self.assertIsNotNone(unavailable.q2_availability)
        self.assertIsNotNone(unavailable.q3_availability)

    def test_q4_retains_for_full_two_hour_ev_and_recovers_only_after_ev_end(self):
        p=plant(capacity_kwh=20,soc_kwh=20,reserve_kwh=5,normal_sell_cutoff_pct=20,
                charge_kw=12,discharge_kw=12,eta_charge=.95,eta_discharge=.95)
        dawn=T0.replace(hour=6)+timedelta(days=1)
        slots=[Slot(T0,60,0,0,30,10,True)]
        for half_hour in range(30):
            start=dawn+timedelta(minutes=30*half_hour)
            hour=start.hour
            pv=.2 if hour<8 else 1.5 if hour<10 else 3.0 if hour<12 else 4.0 if hour<16 else 2.5 if hour<18 else .5 if hour<20 else 0.0
            slots.append(Slot(start,30,pv,.5,30,10,True,reserve_kwh=5))
        results=[]
        for hour in (6,8,10,14):
            ev_start=dawn+timedelta(hours=hour-6)
            ev_end=ev_start+timedelta(hours=2)
            adjusted=[]
            for slot in slots:
                ev=6.0 if ev_start<=slot.start<ev_end else 0.0
                adjusted.append(Slot(slot.start,slot.minutes,slot.pv_kw,slot.load_kw+ev,
                    slot.import_c_kwh,slot.fit_c_kwh,slot.confirmed,
                    reserve_kwh=slot.reserve_kwh))
            end_index=next(i for i,s in enumerate(adjusted) if s.start>=dawn+timedelta(hours=14,minutes=30))
            plan=vo(p,adjusted,next_pv_start=1,next_pv_end=end_index,
                    planned_ev=(ev_start,ev_end))
            self.assertTrue(plan.q4_recovery_available)
            self.assertLessEqual(plan.q4_next_cycle_saleable_kwh,plan.q2_saleable_kwh)
            retained=plan.q2_saleable_kwh-plan.q4_next_cycle_saleable_kwh
            self.assertGreaterEqual(retained,0)
            results.append(retained)
        self.assertGreater(results[0],results[1])
        self.assertGreater(results[1],results[2])
        self.assertGreater(results[2],results[3])

    def test_q4_unavailable_when_ev_end_exceeds_covered_pv_period(self):
        p=plant(capacity_kwh=20,soc_kwh=15,reserve_kwh=5,normal_sell_cutoff_pct=60)
        slots=[Slot(T0,60,0,0,30,10,True),
               Slot(T0+timedelta(hours=12),60,1,.5,30,10,True,reserve_kwh=5),
               Slot(T0+timedelta(hours=13),60,0,.5,30,10,True,reserve_kwh=5)]
        plan=vo(p,slots,next_pv_start=1,next_pv_end=2,
                planned_ev=(T0+timedelta(hours=12),T0+timedelta(hours=15)))
        self.assertFalse(plan.q4_recovery_available)
        self.assertEqual(plan.q4_next_cycle_saleable_kwh,0)
        self.assertGreater(plan.q2_saleable_kwh,0)
        self.assertEqual(plan.issues,())

    def test_q4_uses_feasible_pre_reset_capacity_not_post_reset_spike(self):
        reset = T0 + timedelta(minutes=190)
        prices = [Slot(T0, 5, 0, 0, 4000, 65.0, True),
                  Slot(T0 + timedelta(minutes=5), 5, 0, 0, 4000, 75.91, True),
                  Slot(T0 + timedelta(minutes=10), 30, 0, 0, 4000, 72.37, True)]
        prices.extend(Slot(T0 + timedelta(minutes=40 + 30 * i), 30, 0, 0,
                           4000, 40.0, True) for i in range(5))
        prices.append(Slot(reset, 5, 1, 0, 4000, 2407.56, True))
        enough = plant(soc_kwh=10, reserve_kwh=5, capacity_kwh=31.2)
        enough_plan = vo(enough, prices, next_pv_start=8, next_pv_end=9)
        self.assertAlmostEqual(enough_plan.q4_next_cycle_saleable_kwh, 2.283,
                               places=3)
        self.assertEqual(enough_plan.q4_deadline, reset)
        self.assertEqual(enough_plan.q4_availability.earliest, T0)
        self.assertEqual(enough_plan.q4_availability.deadline, reset)
        self.assertEqual(len(enough_plan.q4_slot_capacity_kwh), 8)
        # Two pre-reset high-price intervals provide 5.833 kWh, enough for
        # this 5 kWh tranche. The much larger post-reset price is ignored.
        self.assertEqual(va(enough, prices, enough_plan).intent, Intent.SELF_CONSUME)

        lacking = plant(soc_kwh=28.67, reserve_kwh=5, capacity_kwh=31.2)
        lacking_plan = vo(lacking, prices, next_pv_start=8, next_pv_end=9)
        self.assertAlmostEqual(lacking_plan.q4_next_cycle_saleable_kwh, 20.953,
                               places=3)
        # The two better pre-reset intervals offer only 5.833 kWh, so the
        # current 65c slot is selected for this 23.67 kWh tranche. The 24.0756
        # post-reset price cannot defer it.
        decision = va(lacking, prices, lacking_plan)
        self.assertEqual(decision.intent, Intent.SELL)
        self.assertEqual(decision.reason_code, "q4_best_supported_sell")
        self.assertLessEqual(decision.quantity_kwh, 10 * 5 / 60 + 1e-9)
        self.assertLessEqual(decision.ess_kw, 10 + 1e-9)

    def test_q4_does_not_sell_below_stored_sale_floor_for_later_spike(self):
        p = plant(soc_kwh=7, reserve_kwh=5, capacity_kwh=20,
                  stored_sale_floor_c_kwh=5)
        slots = [Slot(T0, 5, 0, 0, 20, 4.99, True),
                 Slot(T0 + timedelta(minutes=5), 5, 0, 0, 20, 84, True),
                 Slot(T0 + timedelta(minutes=10), 5, 0, 0, 20, 2407.56, True),
                 Slot(T0 + timedelta(minutes=15), 5, 1, 0, 20, 2407.56, True)]
        plan = vo(p, slots, next_pv_start=3, next_pv_end=4)
        self.assertEqual(va(p, slots, plan).intent, Intent.SELF_CONSUME)

    def test_sale_is_limited_by_actual_pcs_headroom(self):
        p = plant(soc_kwh=15, reserve_kwh=5, pcs_kw=12, export_kw=10)
        slots = [Slot(T0, 5, 2.8, 2.8, 20, 12, True),
                 Slot(T0 + timedelta(minutes=5), 5, 0, 0, 20, 8, True),
                 Slot(T0 + timedelta(hours=24), 60, 1, 0, 20, 8, True)]
        plan = vo(p, slots, next_pv_start=2, next_pv_end=3)
        dec = va(p, slots, plan)
        self.assertEqual(dec.intent, Intent.SELL)
        self.assertLessEqual(dec.grid_kw, 9.2 + 1e-9)

    def test_final_partial_energy_never_overshoots(self):
        p = plant(soc_kwh=5.2, reserve_kwh=5)
        slots = [Slot(T0, 5, 0, 0, 20, 10, True),
                 Slot(T0 + timedelta(minutes=5), 5, 0, 0, 20, 8, True),
                 Slot(T0 + timedelta(hours=24), 60, 1, 0, 20, 8, True)]
        plan = vo(p, slots, next_pv_start=2, next_pv_end=3)
        dec = va(p, slots, plan)
        self.assertEqual(dec.intent, Intent.SELL)
        self.assertLessEqual(dec.quantity_kwh, .2 + 1e-9)

    def test_unsafe_confirmed_pair_rejects_both(self):
        slots = [Slot(T0, 5, 0, 0, -5, 20, True)]
        plan = vo(plant(), slots, next_pv_start=1, next_pv_end=1)
        self.assertEqual(va(plant(), slots, plan).intent, Intent.SAFE_FALLBACK)

    def test_stale_price_or_telemetry_returns_safe_review_intent(self):
        for slot in [Slot(T0, 5, 0, 0, 20, 5, True, price_fresh=False),
                     Slot(T0, 5, 0, 0, 20, 5, True, telemetry_fresh=False),
                     Slot(T0, 5, 0, 0, 20, 5, True, authority=False),
                     Slot(T0, 5, 0, 0, 20, 5, True, grid_connected=False)]:
            plan = vo(plant(), [slot], next_pv_start=1, next_pv_end=1)
            decision = va(plant(), [slot], plan)
            self.assertEqual(decision.intent, Intent.SAFE_FALLBACK)
            self.assertEqual(decision.grid_kw, 0)
            self.assertEqual(decision.ess_kw, 0)

    def test_sydney_summer_boundary_is_timezone_aware(self):
        a = datetime(2026, 12, 31, 23, 55, tzinfo=SYD)
        b = a + timedelta(minutes=10)
        self.assertEqual((a.utcoffset(), b.utcoffset()), (timedelta(hours=11), timedelta(hours=11)))
        plan = vo(plant(), [Slot(a, 5, 0, 0), Slot(b, 5, 0, 0)],
                  next_pv_start=1, next_pv_end=2)
        self.assertFalse(plan.issues)

    def test_timestamped_cutoff_and_reserve_schedule_edges(self):
        cutoff = [(T0, 20), (T0 + timedelta(minutes=5), 25),
                  (T0 + timedelta(minutes=10), 30)]
        glide = [(T0, 10), (T0 + timedelta(minutes=5), 15),
                 (T0 + timedelta(minutes=10), 20)]
        self.assertEqual(scheduled_value(cutoff, T0 + timedelta(minutes=4), 15), 20)
        self.assertEqual(scheduled_value(cutoff, T0 + timedelta(minutes=5), 15), 25)
        self.assertEqual(scheduled_value(cutoff, T0 + timedelta(minutes=10), 15), 30)
        self.assertEqual(scheduled_value(glide, T0 + timedelta(minutes=4), 5), 10)
        self.assertEqual(scheduled_value(glide, T0 + timedelta(minutes=5), 5), 15)
        self.assertEqual(scheduled_value(glide, T0 + timedelta(minutes=10), 5), 20)

    def test_order_inside_flat_price_block_changes_import_need(self):
        p = plant(soc_kwh=1, reserve_kwh=0.8, capacity_kwh=2)
        deficit = Slot(T0, 30, 0, 1.2, 20, 5, True)
        surplus = Slot(T0 + timedelta(minutes=30), 30, 1.2, 0, 20, 5, True)
        early = simulate(p, deficit)
        late = simulate(plant(soc_kwh=early.soc_end_kwh, reserve_kwh=0.8, capacity_kwh=2), surplus)
        self.assertAlmostEqual(early.grid_to_load_kwh, 0.4)
        self.assertAlmostEqual(late.grid_to_load_kwh, 0)
        rev_first = simulate(p, surplus)
        rev_second = simulate(plant(soc_kwh=rev_first.soc_end_kwh, reserve_kwh=0.8, capacity_kwh=2), deficit)
        self.assertAlmostEqual(rev_second.grid_to_load_kwh, 0)

    def test_firm_buy_waits_for_cheaper_later_confirmed_slot(self):
        slots = [Slot(T0, 5, 0, 4, 17, 5, True, firm_load_kw=4),
                 Slot(T0 + timedelta(minutes=5), 5, 0, 0, 14, 5, True)]
        p = plant(soc_kwh=5, reserve_kwh=5)
        plan = vo(p, slots, next_pv_start=2, next_pv_end=2)
        self.assertEqual(va(p, slots, plan).intent, Intent.SELF_CONSUME)

    def test_stage_one_uses_resolved_q4_instead_of_unconditional_q2_fallback(self):
        p=plant(soc_kwh=10,reserve_kwh=5,normal_sell_cutoff_pct=0)
        slots=[Slot(T0,5,0,0,100,30,True),
               Slot(T0+timedelta(minutes=5),5,0,0,100,12,True),
               Slot(T0+timedelta(minutes=10),5,1,0,100,12,True)]
        plan=vo(p,slots,next_pv_start=2,next_pv_end=None)
        self.assertFalse(plan.next_cycle_complete)
        self.assertAlmostEqual(plan.q2_saleable_kwh,5.0)
        self.assertGreaterEqual(plan.q4_next_cycle_saleable_kwh,0.0)
        self.assertLessEqual(plan.q4_next_cycle_saleable_kwh,plan.q2_saleable_kwh)
        self.assertTrue(plan.q4_recovery_available)
        self.assertEqual(plan.q4_replacement_need_kwh,0.0)
        self.assertIsNone(plan.q2_replacement_obligation)
        decision=va(p,slots,plan)
        self.assertEqual(decision.intent,Intent.SELL)
        self.assertGreater(decision.quantity_kwh,0)
        self.assertEqual(decision.reason_code,"q4_best_supported_sell")

    def test_q4_unavailable_incomplete_forecast_keeps_pure_q2_fallback(self):
        p=plant(soc_kwh=15,reserve_kwh=1,normal_sell_cutoff_pct=20)
        slots=[Slot(T0,60,0,0,100,60,True),
               Slot(T0+timedelta(hours=24),60,0,0,100,5,True)]
        plan=vo(p,slots,next_pv_start=1,next_pv_end=None)
        self.assertFalse(plan.q4_recovery_available)
        self.assertGreater(plan.q2_saleable_kwh,0)
        decision=va(p,slots,plan)
        self.assertEqual(decision.intent,Intent.SELL)
        self.assertEqual(decision.reason_code,"q2_surplus_sale")

    def test_q4_resolved_zero_uses_conditional_q2_not_stage_fallback(self):
        p=plant(soc_kwh=15,reserve_kwh=5,normal_sell_cutoff_pct=20)
        slots=[Slot(T0,60,0,0,100,60,True),
               Slot(T0+timedelta(hours=24),60,0,10,100,5,True)]
        plan=vo(p,slots,next_pv_start=1,next_pv_end=2,q2_cycle_complete=False)
        self.assertTrue(plan.q4_recovery_available)
        self.assertEqual(plan.q4_next_cycle_saleable_kwh,0)
        self.assertIsNotNone(plan.q2_replacement_obligation)
        self.assertEqual(va(p,slots,plan).intent,Intent.SELF_CONSUME)

    def test_fully_covered_but_physically_unreachable_recovery_is_resolved_zero(self):
        p=plant(soc_kwh=10,reserve_kwh=1,normal_sell_cutoff_pct=20)
        slots=[Slot(T0,60,0,0,100,60,True),
               Slot(T0+timedelta(hours=24),60,0,12,100,5,True)]
        plan=vo(p,slots,next_pv_start=1,next_pv_end=2,q2_cycle_complete=True)
        self.assertTrue(plan.q4_recovery_available)
        self.assertEqual(plan.q4_next_cycle_saleable_kwh,0)
        self.assertIsNotNone(plan.q2_replacement_obligation)
        self.assertEqual(va(p,slots,plan).intent,Intent.SELF_CONSUME)

    def test_ev_ending_at_last_covered_interval_boundary_is_included(self):
        p=plant(soc_kwh=15,reserve_kwh=5,normal_sell_cutoff_pct=20)
        dawn=T0+timedelta(days=1)
        slots=[Slot(T0,60,0,0,30,10,True)]
        slots.extend(Slot(dawn+timedelta(hours=i),60,1,.5,30,10,True,
                          reserve_kwh=5) for i in range(3))
        ev_start=dawn+timedelta(hours=1)
        ev_end=dawn+timedelta(hours=3)
        plan=vo(p,slots,next_pv_start=1,next_pv_end=4,
                planned_ev=(ev_start,ev_end))
        self.assertTrue(plan.q4_recovery_available)

    def test_stage_one_q2_still_respects_stored_sale_floor(self):
        p=plant(soc_kwh=10,reserve_kwh=5,normal_sell_cutoff_pct=0)
        slots=[Slot(T0,5,0,0,100,4,True),
               Slot(T0+timedelta(minutes=5),5,0,0,100,4,True)]
        plan=vo(p,slots,next_pv_start=2,next_pv_end=None)
        self.assertEqual(va(p,slots,plan).intent,Intent.SELF_CONSUME)


if __name__ == "__main__":
    unittest.main(verbosity=2)
