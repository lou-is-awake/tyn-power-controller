"""Fresh Vo/Va decision engine for the 29 Dec 2026 offline contract.

The physical kernel uses one signed AC exchange per interval. PV serving load
and PV-to-battery DC charging are independent paths; battery AC conversion is
never simultaneously charged and discharged.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
import heapq
from typing import Optional


class Intent(str, Enum):
    SELF_CONSUME = "self_consume"
    SAFE_FALLBACK = "safe_fallback"
    BUY = "buy"
    SELL = "sell"
    RELEASE_PV = "release_pv"
    RATION_ESS = "ration_ess"
    REVIEW = "review_no_trade"


@dataclass(frozen=True)
class Slot:
    start: datetime
    minutes: int
    pv_kw: float
    load_kw: float
    import_c_kwh: Optional[float] = None
    fit_c_kwh: Optional[float] = None
    confirmed: bool = False
    firm_load_kw: Optional[float] = None
    price_fresh: bool = True
    telemetry_fresh: bool = True
    authority: bool = True
    grid_connected: bool = True
    reserve_kwh: Optional[float] = None
    # The first slot is the real current interval.  Its projected reserve may
    # never be lowered below the measured/current plant floor.  Later slots
    # use their timestamped schedule value exactly.  None keeps the legacy
    # conservative behaviour for external callers that do not identify the
    # current interval explicitly.
    current_interval: Optional[bool] = None

    @property
    def hours(self) -> float:
        return self.minutes / 60.0


@dataclass(frozen=True)
class Plant:
    capacity_kwh: float
    soc_kwh: float
    reserve_kwh: float
    charge_kw: float
    discharge_kw: float
    pcs_kw: float
    site_import_kw: float
    export_kw: float = 10.0
    eta_charge: float = 0.95
    eta_discharge: float = 0.95
    eta_grid_charge: Optional[float] = None
    eta_pv_to_ac: float = 1.0
    wear_c_kwh: float = 0.0
    stored_sale_floor_c_kwh: float = 5.0
    curtailment_threshold_c_kwh: Optional[float] = None
    normal_sell_cutoff_pct: float = 20.0
    q2_min_net_arbitrage_margin_c_kwh: float = 30.0


@dataclass(frozen=True)
class Flow:
    pv_to_load_kwh: float
    pv_to_ess_kwh: float
    pv_to_export_kwh: float
    ess_to_load_kwh: float
    ess_to_export_kwh: float
    grid_to_load_kwh: float
    grid_to_ess_kwh: float
    grid_export_kwh: float
    curtailed_pv_kwh: float
    unmet_load_kwh: float
    soc_end_kwh: float
    balance_error_kwh: float


@dataclass(frozen=True)
class Volume:
    kwh: float
    earliest: Optional[datetime]
    deadline: Optional[datetime]
    cumulative_kwh: tuple[tuple[datetime, float], ...]


def _slot_reserve_kwh(plant: Plant, slot: Slot) -> float:
    """Return the applicable per-interval floor without pinning future rows.

    `plant.reserve_kwh` is authoritative for the present interval.  Forecast
    rows carry their own timestamped reserve glide; future rows must use that
    value, rather than inheriting today's higher reserve.  The compatibility
    default remains conservative when a caller has not marked intervals.
    """
    if slot.reserve_kwh is None:
        return plant.reserve_kwh
    if slot.current_interval is False:
        return slot.reserve_kwh
    return max(plant.reserve_kwh, slot.reserve_kwh)


@dataclass(frozen=True)
class GridLoadObligation:
    """Incremental later grid-to-load service caused by releasing Q2 inventory."""
    stored_kwh: float
    grid_load_kwh: float
    earliest: Optional[datetime]
    deadline: Optional[datetime]
    imports: tuple[tuple[datetime, float], ...]


@dataclass(frozen=True)
class PhysicalPlan:
    q1_firm_need: Volume
    q1_conditional_need_kwh: float
    q2_saleable_kwh: float
    q2_availability: Volume
    q3_surplus_pv_kwh: float
    q3_availability: Volume
    q4_next_cycle_saleable_kwh: float
    q4_replacement_need_kwh: float
    q4_replacement_deadline: Optional[datetime]
    q4_deadline: Optional[datetime]
    q4_availability: Volume
    q4_slot_capacity_kwh: tuple[tuple[datetime, float], ...]
    q2_replacement_obligation: Optional[GridLoadObligation]
    load_reserved_obligation: Optional[GridLoadObligation]
    flows: tuple[Flow, ...]
    issues: tuple[str, ...] = ()
    next_cycle_complete: bool = True
    q4_recovery_available: bool = True
    q4_unavailable_reason: Optional[str] = None
    ev_schedule_complete: bool = True


@dataclass(frozen=True)
class Decision:
    intent: Intent
    grid_kw: float
    ess_kw: float
    quantity_kwh: float
    deadline: Optional[datetime]
    explanation: str
    reason_code: str = ""
    export_limit_kw: Optional[float] = None
    load_reserved_stored_kwh: float = 0.0

    def __post_init__(self):
        if not self.reason_code:
            defaults = {
                Intent.SELF_CONSUME: "neutral_self_consume",
                Intent.SAFE_FALLBACK: "safe_fallback_invalid_or_unavailable_input",
                Intent.BUY: "firm_need_buy",
                Intent.SELL: "economic_sell",
                Intent.RELEASE_PV: "release_pv",
                Intent.RATION_ESS: "ration_ess",
                Intent.REVIEW: "policy_review",
            }
            object.__setattr__(self, "reason_code", defaults[self.intent])
        if self.export_limit_kw is None and self.intent == Intent.SELF_CONSUME:
            object.__setattr__(self, "export_limit_kw", 10.0)
        elif self.export_limit_kw is None and self.intent in (Intent.SAFE_FALLBACK, Intent.BUY):
            object.__setattr__(self, "export_limit_kw", 0.0)
        elif self.export_limit_kw is None and self.intent in (Intent.SELL, Intent.RELEASE_PV):
            object.__setattr__(self, "export_limit_kw", max(0.0, self.grid_kw))


def _valid(plant: Plant, slots: list[Slot]) -> list[str]:
    issues: list[str] = []
    if not slots:
        issues.append("empty_horizon")
    # A measured SOC below reserve is a valid plant state and creates a Q1
    # shortfall.  It is not malformed telemetry and must not force fallback.
    if not (0 <= plant.soc_kwh <= plant.capacity_kwh and
            0 <= plant.reserve_kwh <= plant.capacity_kwh):
        issues.append("invalid_soc_or_reserve")
    if min(plant.charge_kw, plant.discharge_kw, plant.pcs_kw,
           plant.site_import_kw, plant.export_kw) < 0:
        issues.append("negative_limit")
    if not (0 < plant.eta_charge <= 1 and 0 < plant.eta_discharge <= 1 and
            0 < (plant.eta_grid_charge or plant.eta_charge) <= 1 and
            0 < plant.eta_pv_to_ac <= 1):
        issues.append("invalid_efficiency")
    last = None
    for s in slots:
        if s.minutes <= 0 or s.pv_kw < 0 or s.load_kw < 0:
            issues.append("invalid_slot")
        if (s.reserve_kwh is not None and
                not 0 <= s.reserve_kwh <= plant.capacity_kwh):
            issues.append("invalid_slot_reserve")
        if s.start.tzinfo is None:
            issues.append("naive_timestamp")
        if last is not None and s.start <= last:
            issues.append("unordered_slots")
        last = s.start
    return issues


def simulate(plant: Plant, slot: Slot, *, grid_charge_kw: float = 0.0,
             export_request_kw: float = 0.0, soc_kwh: Optional[float] = None,
             passive_pv_export: bool = False,
             pv_export_limit_kw: Optional[float] = None,
             allow_ess_export: bool = True,
             discharge_floor_kwh: Optional[float] = None) -> Flow:
    """Simulate one slot on one common site boundary."""
    soc = plant.soc_kwh if soc_kwh is None else soc_kwh
    h = slot.hours
    pv, load = slot.pv_kw * h, slot.load_kw * h
    if grid_charge_kw < 0 or export_request_kw < 0:
        raise ValueError("requests use nonnegative magnitudes")
    if grid_charge_kw > 0 and export_request_kw > 0:
        raise ValueError("opposing AC converter directions")
    slot_reserve = _slot_reserve_kwh(plant, slot)
    if discharge_floor_kwh is None:
        discharge_floor = max(slot_reserve,
            plant.capacity_kwh * plant.normal_sell_cutoff_pct / 100.0
            if export_request_kw > 0 else slot_reserve)
    else:
        discharge_floor = max(slot_reserve, discharge_floor_kwh)
    if discharge_floor > plant.capacity_kwh:
        raise ValueError("discharge floor exceeds battery capacity")

    # PV is a DC source; load/export are on the AC boundary. Convert exactly
    # once and reserve converter headroom for household supply first.
    pv_load = min(pv * plant.eta_pv_to_ac, load, plant.pcs_kw * h)
    residual = load - pv_load
    pv_surplus = max(0.0, pv - pv_load / plant.eta_pv_to_ac)
    room_stored = max(0.0, plant.capacity_kwh - soc)
    # Do not charge ESS from PV while the same battery is discharging to load.
    pv_ess = 0.0 if export_request_kw > 0 or (residual > 1e-12 and grid_charge_kw <= 0) else min(
        pv_surplus, plant.charge_kw * h / plant.eta_charge,
        room_stored / plant.eta_charge)
    pv_surplus -= pv_ess
    grid_ess = ess_load = ess_export = pv_export = 0.0

    if export_request_kw > 0:
        # Sale suppresses charge. PV and ESS discharge first cover site load;
        # only the remaining single-direction AC output may reach the grid.
        pv_export = min(pv_surplus * plant.eta_pv_to_ac, export_request_kw * h,
                        plant.export_kw * h,
                        max(0.0, plant.pcs_kw * h - pv_load))
        out_cap = min(export_request_kw * h, plant.export_kw * h)
        out_cap = min(out_cap, max(0.0, plant.pcs_kw * h - pv_load))
        stored_output = max(0.0, soc - discharge_floor) * plant.eta_discharge
        ess_load = min(residual, stored_output, plant.discharge_kw * h,
                       max(0.0, plant.pcs_kw * h - pv_load))
        ess_export = min(max(0.0, out_cap - pv_export) if allow_ess_export else 0.0,
                         max(0.0, plant.discharge_kw * h - ess_load),
                         max(0.0, stored_output - ess_load),
                         max(0.0, plant.pcs_kw * h - pv_load - ess_load - pv_export))
    elif grid_charge_kw <= 0 and residual > 0:
        stored_output = max(0.0, soc - discharge_floor) * plant.eta_discharge
        ess_load = min(residual, stored_output, plant.discharge_kw * h,
                       max(0.0, plant.pcs_kw * h - pv_load))

    elif passive_pv_export and grid_charge_kw <= 0:
        fit = slot.fit_c_kwh
        threshold = plant.curtailment_threshold_c_kwh
        permitted = (slot.confirmed and fit is not None and fit >= 0 and
                     (threshold is None or fit >= threshold))
        limit_kw = (plant.export_kw if pv_export_limit_kw is None
                    else min(plant.export_kw, max(0.0, pv_export_limit_kw)))
        if permitted and limit_kw > 0:
            pv_export = min(pv_surplus * plant.eta_pv_to_ac, limit_kw * h,
                            max(0.0, plant.pcs_kw * h - pv_load))

    grid_load = min(max(0.0, residual - ess_load), plant.site_import_kw * h)
    unmet = max(0.0, residual - ess_load - grid_load)
    if grid_charge_kw > 0:
        room_stored = max(0.0, plant.capacity_kwh - soc - pv_ess * plant.eta_charge)
        pv_charge_kw = pv_ess * plant.eta_charge / h
        rate_room_kw = max(0.0, plant.charge_kw - pv_charge_kw)
        site_import_room_kw = max(0.0, plant.site_import_kw - grid_load / h)
        eta_grid = plant.eta_grid_charge or plant.eta_charge
        ac_kw = min(grid_charge_kw, plant.pcs_kw, site_import_room_kw,
                    rate_room_kw / eta_grid)
        grid_ess = min(ac_kw * h, room_stored / eta_grid)
    grid_export = pv_export + ess_export
    curtailed = max(0.0, pv_surplus - pv_export / plant.eta_pv_to_ac)
    eta_grid = plant.eta_grid_charge or plant.eta_charge
    soc_end = (soc + pv_ess * plant.eta_charge + grid_ess * eta_grid
               - (ess_load + ess_export) / plant.eta_discharge)
    # A reserve floor limits discharge; it is not stored energy.  If a fresh
    # measurement begins below the configured reserve, preserve that real SOC
    # until charging actually raises it instead of clamping upward for free.
    soc_lower_bound = min(soc, discharge_floor)
    soc_end = min(plant.capacity_kwh, max(soc_lower_bound, soc_end))
    balance_error = pv_load + ess_load + grid_load + unmet - load
    return Flow(pv_load, pv_ess, pv_export, ess_load, ess_export,
                grid_load, grid_ess, grid_export, curtailed, unmet,
                soc_end, balance_error)


def _required_inventory(slots: list[Slot], plant: Plant) -> tuple[float, Optional[datetime]]:
    """Minimum start SOC that supplies all modeled load without grid import.

    Uses the same rate-limited chronological kernel as the actual projection,
    so early deficits cannot be repaired by later PV and inverter constraints
    are included. The returned deadline is the first unmet interval end at the
    plant's present SOC.
    """
    if not slots:
        return 0.0, None

    deadline = None
    soc = plant.soc_kwh
    for slot in slots:
        f = simulate(plant, slot, soc_kwh=soc)
        if f.grid_to_load_kwh > 1e-9 and deadline is None:
            deadline = slot.start + timedelta(minutes=slot.minutes)
        soc = f.soc_end_kwh
    # Backward viability recurrence. This is equivalent to binary-searching
    # the same deterministic kernel, but linear in horizon length: an interval
    # either needs stored energy for residual AC load, or can add direct PV DC.
    start_floor = _slot_reserve_kwh(plant, slots[0])
    required_end = _slot_reserve_kwh(plant, slots[-1])
    for slot in reversed(slots):
        slot_floor = _slot_reserve_kwh(plant, slot)
        # Inventory carried into this interval cannot be below its operating
        # floor, even when a later scheduled floor is lower.
        required_end = max(slot_floor, required_end)
        h = slot.hours
        pv_dc = slot.pv_kw * h
        load_ac = slot.load_kw * h
        pv_ac = min(pv_dc * plant.eta_pv_to_ac, load_ac, plant.pcs_kw * h)
        residual_ac = max(0.0, load_ac - pv_ac)
        if residual_ac > 1e-12:
            converter_room = max(0.0, plant.pcs_kw * h - pv_ac)
            discharge_room = min(plant.discharge_kw * h, converter_room)
            if residual_ac > discharge_room + 1e-9:
                return plant.capacity_kwh - start_floor, deadline
            required_end += residual_ac / plant.eta_discharge
        else:
            pv_dc_surplus = max(0.0, pv_dc - pv_ac / plant.eta_pv_to_ac)
            pv_stored = min(pv_dc_surplus * plant.eta_charge,
                            plant.charge_kw * h)
            required_end = max(slot_floor, required_end - pv_stored)
        if required_end > plant.capacity_kwh + 1e-9:
            return plant.capacity_kwh - start_floor, deadline
    return max(0.0, required_end - start_floor), deadline


def _q4_recovery_requirement(slots: list[Slot], plant: Plant, base_soc: float,
                             q2_kwh: float, target_soc: float,
                             target_after: Optional[datetime] = None
                             ) -> tuple[bool, float]:
    """Find the least Q2 inventory to retain for physical load and refill.

    The deterministic viability search uses the existing chronological
    ``simulate`` kernel. It protects planned load first, then requires the
    forecast SOC to reach the target. Import that remains even with all Q2
    retained is treated as physically unavoidable, not as a new gate.
    """
    if not slots:
        return (target_after is None and base_soc + 1e-9 >= target_soc, 0.0)
    base=max(0.0,min(plant.capacity_kwh,float(base_soc)))
    available=max(0.0,min(float(q2_kwh),plant.capacity_kwh-base))
    def project(retained):
        soc=min(plant.capacity_kwh,base+retained)
        recovered=soc if target_after is None else float('-inf')
        grid_load=0.0
        for slot in slots:
            flow=simulate(plant,slot,soc_kwh=soc)
            grid_load+=flow.grid_to_load_kwh
            soc=flow.soc_end_kwh
            interval_end=slot.start+timedelta(minutes=slot.minutes)
            if target_after is None:recovered=max(recovered,soc)
            elif interval_end>=target_after:recovered=max(recovered,soc)
        return grid_load,recovered
    minimum_grid,recovered_soc=project(available)
    if recovered_soc+1e-8<target_soc:
        return False,0.0
    # Locate the smallest retained amount that matches the minimum achievable
    # grid-to-load total and reaches cutoff+5. The interval is bounded by Q2.
    low,high=0.0,available
    for _ in range(28):
        middle=(low+high)/2.0
        grid_load,peak=project(middle)
        if grid_load<=minimum_grid+1e-7 and peak+1e-8>=target_soc:
            high=middle
        else:
            low=middle
    return True,min(available,high)


def _stored_export_capacity_kwh(plant: Plant, slot: Slot) -> float:
    """Stored internal kWh deliverable after PV and PCS/export constraints."""
    pv_ac = slot.pv_kw * plant.eta_pv_to_ac
    pv_to_load = min(pv_ac, slot.load_kw, plant.pcs_kw * 1.0)
    grid_headroom = min(plant.export_kw, max(0.0, plant.pcs_kw - pv_to_load))
    pv_export = min(grid_headroom, max(0.0, pv_ac - pv_to_load))
    ess_kw = min(plant.discharge_kw, max(0.0, grid_headroom - pv_export))
    return ess_kw * slot.hours / plant.eta_discharge


def _best_future_fit_after_q4_allocation(slots: list[Slot], plan: PhysicalPlan,
                                         q4_internal_kwh: float,
                                         *, deadline: Optional[datetime] = None) -> Optional[float]:
    """Best FIT with unallocated shared export capacity after Q4 gets first claim."""
    if len(plan.q4_slot_capacity_kwh) < 2:
        return None
    allocations = (_q4_slot_allocations(slots, plan.q4_slot_capacity_kwh,
                                        plan.q4_deadline, q4_internal_kwh)
                   if q4_internal_kwh > 1e-9 else {})
    by_start = {slot.start: slot for slot in slots}
    candidates = []
    for at, capacity_internal in plan.q4_slot_capacity_kwh:
        slot = by_start.get(at)
        if slot is None or slot.fit_c_kwh is None:
            continue
        residual = capacity_internal - allocations.get(at, 0.0)
        if (at != slots[0].start and residual > 1e-9 and
                (deadline is None or at <= deadline)):
            candidates.append(slot.fit_c_kwh)
    return max(candidates) if candidates else None


def _tail_replacement_events(
        obligation: Optional[GridLoadObligation], volume_kwh: float
        ) -> list[tuple[datetime, float, float]]:
    """Map a sale volume to the latest chronologically displaced load blocks.

    Releasing a smaller amount of inventory first exposes the last load block
    the battery would otherwise have served. Returning the obligation's
    average price would erase this inventory chronology.
    """
    if (obligation is None or obligation.stored_kwh <= 1e-9 or
            obligation.grid_load_kwh <= 1e-9 or volume_kwh <= 1e-9):
        return []
    ratio = obligation.grid_load_kwh / obligation.stored_kwh
    remaining = min(volume_kwh, obligation.stored_kwh)
    events: list[tuple[datetime, float, float]] = []
    for at, grid_kwh in sorted(obligation.imports, key=lambda item: item[0],
                               reverse=True):
        if grid_kwh <= 1e-9 or remaining <= 1e-9:
            continue
        stored_capacity = grid_kwh / ratio
        amount = min(remaining, stored_capacity)
        events.append((at, amount, grid_kwh / stored_capacity))
        remaining -= amount
    return events


def _maximum_value_flow(events: list[tuple[str, datetime, float, float]],
                        sale_slots: list[tuple[datetime, float]],
                        scores: dict[tuple[int, int], float]
                        ) -> tuple[dict[str, dict[datetime, float]],
                                   list[float]]:
    """Solve divisible tranche-to-slot allocation with residual reassignment.

    Events are obligation blocks (or one Q4 block); each has a stored-kWh
    supply. A bipartite min-cost flow sends that supply through eligible sale
    slots, whose sink capacities are shared. Reverse residual edges allow an
    earlier allocation to be reassigned when a better global combination is
    found. Only a few tranche/event groups and the bounded Amber horizon are
    involved; no solver dependency is required.
    """
    result: dict[str, dict[datetime, float]] = {
        "q4": {}, "q2": {}, "load_reserved": {}}
    if not events or not sale_slots or not scores:
        return result, [0.0] * len(events)

    source = 0
    event_base = 1
    slot_base = event_base + len(events)
    sink = slot_base + len(sale_slots)
    graph: list[list[list[float | int]]] = [[] for _ in range(sink + 1)]

    def add_edge(u: int, v: int, cap: float, cost: float) -> list[float | int]:
        forward: list[float | int] = [v, len(graph[v]), max(0.0, cap), cost,
                                      max(0.0, cap)]
        backward: list[float | int] = [u, len(graph[u]), 0.0, -cost, 0.0]
        graph[u].append(forward)
        graph[v].append(backward)
        return forward

    for idx, (_, _, event_volume, _) in enumerate(events):
        add_edge(source, event_base + idx, event_volume, 0.0)
    for idx, (_, cap) in enumerate(sale_slots):
        add_edge(slot_base + idx, sink, cap, 0.0)

    refs: list[tuple[int, int, str, datetime, list[float | int]]] = []
    best_slot_cost: list[float] = [0.0] * len(sale_slots)
    for (event_idx, sale_idx), score in sorted(scores.items()):
        tranche, _, event_volume, _ = events[event_idx]
        sale_at, slot_cap = sale_slots[sale_idx]
        edge = add_edge(event_base + event_idx, slot_base + sale_idx,
                        min(event_volume, slot_cap), -score)
        refs.append((event_idx, sale_idx, tranche, sale_at, edge))
        best_slot_cost[sale_idx] = min(best_slot_cost[sale_idx], -score)

    # Initial shortest-path potentials for this acyclic forward network.
    potential = [0.0] * len(graph)
    for idx, value in enumerate(best_slot_cost):
        potential[slot_base + idx] = value
    potential[sink] = min(best_slot_cost, default=0.0)

    while True:
        dist = [float("inf")] * len(graph)
        prev_node = [-1] * len(graph)
        prev_edge = [-1] * len(graph)
        dist[source] = 0.0
        queue: list[tuple[float, int]] = [(0.0, source)]
        while queue:
            d, u = heapq.heappop(queue)
            if d > dist[u] + 1e-12:
                continue
            for edge_idx, edge in enumerate(graph[u]):
                v, _, cap, cost, _ = edge
                if cap <= 1e-10:
                    continue
                reduced = float(cost) + potential[u] - potential[int(v)]
                if reduced < 0.0 and reduced > -1e-8:
                    reduced = 0.0
                nd = d + reduced
                if nd + 1e-12 < dist[int(v)]:
                    dist[int(v)] = nd
                    prev_node[int(v)] = u
                    prev_edge[int(v)] = edge_idx
                    heapq.heappush(queue, (nd, int(v)))
        if prev_node[sink] < 0:
            break
        for node, value in enumerate(dist):
            if value < float("inf"):
                potential[node] += value
        path_cost = potential[sink] - potential[source]
        if path_cost >= -1e-10:
            break
        amount = float("inf")
        node = sink
        while node != source:
            u, edge_idx = prev_node[node], prev_edge[node]
            amount = min(amount, float(graph[u][edge_idx][2]))
            node = u
        if amount <= 1e-10 or amount == float("inf"):
            break
        node = sink
        while node != source:
            u, edge_idx = prev_node[node], prev_edge[node]
            edge = graph[u][edge_idx]
            edge[2] = float(edge[2]) - amount
            reverse = graph[node][int(edge[1])]
            reverse[2] = float(reverse[2]) + amount
            node = u

    event_used = [0.0] * len(events)
    for event_idx, _, tranche, sale_at, edge in refs:
        flow = float(edge[4]) - float(edge[2])
        if flow > 1e-9:
            result[tranche][sale_at] = result[tranche].get(sale_at, 0.0) + flow
            event_used[event_idx] += flow
    return result, event_used


def _economic_sale_allocation(plant: Plant, slots: list[Slot],
                              plan: PhysicalPlan, sell_reserve: float,
                              floor: float, *,
                              current_fit_c_kwh: Optional[float] = None
                              ) -> dict[str, dict[datetime, float]]:
    """Allocate all eligible stored-energy tranches over one shared horizon.

    This is a small divisible, deterministic economic dispatch: each feasible
    tranche/slot pair has a net value per exported kWh, all pairs share the
    same physical slot capacity, and the highest-value pairs claim capacity
    first. Only the current-slot allocation is executed; the horizon is
    recomputed on the next confirmed interval.
    """
    empty = {"q4": {}, "q2": {}, "load_reserved": {}}
    # Stored-energy sale economics use the Q4 result when physical forecast
    # coverage resolved it, regardless of the independent Q2 stage flag.
    # Only an unresolved Q4 permits the bounded pure-Q2 fallback below.
    if not slots:
        return empty
    slot_by_time = {slot.start: slot for slot in slots}
    if not getattr(plan,"ev_schedule_complete",True):
        # An enabled recurring EV obligation was actively omitted. Do not use
        # pure-Q2 fallback to sell inventory against an unknown load.
        return empty
    if not getattr(plan,"q4_recovery_available",getattr(plan,"next_cycle_complete",True)):
        # An incomplete Q4 forecast cannot establish conditional replacement
        # cost. Allocate proven Q2 stored surplus only, without booking a
        # speculative grid replacement; retain the existing floor and wear.
        deadline=plan.q2_availability.deadline
        volume=min(plan.q2_saleable_kwh,max(0.0,plant.soc_kwh-sell_reserve))
        if deadline is None or volume<=1e-9:return empty
        sale_slots=[];sale_fits=[]
        for index,slot in enumerate(slots):
            if slot.start>=deadline:break
            capacity=_stored_export_capacity_kwh(plant,slot)
            fit=current_fit_c_kwh if index==0 and current_fit_c_kwh is not None else slot.fit_c_kwh
            if capacity>1e-9 and fit is not None and (index==0 or slot.price_fresh):
                sale_slots.append((slot.start,capacity));sale_fits.append(fit)
        events=[("q2",deadline,volume,0.0)]
        scores={}
        for idx,((at,_),fit) in enumerate(zip(sale_slots,sale_fits)):
            net=fit-plant.wear_c_kwh/plant.eta_discharge
            if net+1e-9>=floor:scores[(0,idx)]=net
        allocation,_=_maximum_value_flow(events,sale_slots,scores)
        return {"q4":{},"q2":allocation.get("q2",{}),"load_reserved":{}}
    capacity = dict(plan.q4_slot_capacity_kwh)
    total_above_floor = max(0.0, plant.soc_kwh - sell_reserve)
    q4_volume = min(plan.q4_availability.kwh, total_above_floor)
    q2_volume = 0.0
    if plan.q2_replacement_obligation is not None:
        q2_volume = min(
            plan.q2_replacement_obligation.stored_kwh,
            max(0.0, plan.q2_saleable_kwh - plan.q4_next_cycle_saleable_kwh),
            max(0.0, total_above_floor - q4_volume))
    load_obligation = plan.load_reserved_obligation
    load_volume = (0.0 if load_obligation is None else
                   min(load_obligation.stored_kwh,
                       max(0.0, total_above_floor - q4_volume - q2_volume)))
    q2_deadline = plan.q2_availability.deadline
    q4_covered = (plan.q4_deadline is not None and all(
        x.fit_c_kwh is not None
        for x in slots[1:] if x.start <= plan.q4_deadline))
    q2_covered = (q2_deadline is not None and all(
        x.fit_c_kwh is not None and x.price_fresh
        for x in slots[1:] if x.start <= q2_deadline))
    load_deadline = (None if load_obligation is None
                     else load_obligation.deadline)
    load_covered = (load_deadline is not None and all(
        x.fit_c_kwh is not None and x.price_fresh
        for x in slots[1:] if x.start <= load_deadline))

    sale_slots: list[tuple[datetime, float]] = []
    sale_fits: list[Optional[float]] = []
    for at, cap in sorted(capacity.items()):
        slot = slot_by_time.get(at)
        if slot is None or cap <= 1e-9:
            continue
        if at != slots[0].start and not slot.price_fresh:
            continue
        fit = (current_fit_c_kwh if at == slots[0].start and
               current_fit_c_kwh is not None else slot.fit_c_kwh)
        if fit is None:
            continue
        sale_slots.append((at, cap))
        sale_fits.append(fit)

    # Event supplies represent individual direct grid-to-load blocks.  The
    # executor can ration ESS discharge at any such block, so an inexpensive
    # earlier block may be grid-served while inventory is retained for a more
    # expensive later block (and vice versa).  Keep every chronological block
    # available to the joint allocation.
    events: list[tuple[str, datetime, float, float]] = []
    if q4_covered and plan.q4_deadline is not None and q4_volume > 1e-9:
        events.append(("q4", plan.q4_deadline, q4_volume, 0.0))

    def add_obligation_events(tranche: str,
                              obligation: Optional[GridLoadObligation],
                              volume: float, covered: bool) -> None:
        if (not covered or obligation is None or volume <= 1e-9 or
                obligation.grid_load_kwh <= 1e-9):
            return
        slot_lookup = {x.start: x for x in slots}
        tranche_events: list[tuple[str, datetime, float, float]] = []
        ratio = obligation.grid_load_kwh / obligation.stored_kwh
        remaining = min(volume, obligation.stored_kwh)
        for event_at, grid_amount in sorted(obligation.imports):
            if remaining <= 1e-9:
                break
            service_ratio = ratio
            stored_amount = min(remaining, grid_amount / ratio)
            remaining -= stored_amount
            grid_slot = slot_lookup.get(event_at)
            if (grid_slot is None or grid_slot.import_c_kwh is None or
                    not grid_slot.price_fresh):
                return
            # Cost per exported kWh for this particular chronological block.
            import_cost = grid_slot.import_c_kwh * service_ratio / plant.eta_discharge
            tranche_events.append((tranche, event_at, stored_amount, import_cost))
        events.extend(tranche_events)

    add_obligation_events("q2", plan.q2_replacement_obligation,
                          q2_volume, q2_covered)
    add_obligation_events("load_reserved", load_obligation,
                          load_volume, load_covered)
    if not events or not sale_slots:
        return {"q4": {}, "q2": {}, "load_reserved": {}}

    scores: dict[tuple[int, int], float] = {}
    for event_idx, (tranche, event_at, _, replacement_cost) in enumerate(events):
        deadline = (plan.q4_deadline if tranche == "q4" else
                    q2_deadline if tranche == "q2" else load_deadline)
        for sale_idx, (sale_at, _) in enumerate(sale_slots):
            if sale_at >= event_at or deadline is None or sale_at > deadline:
                continue
            fit = sale_fits[sale_idx]
            if tranche == "q4":
                value = fit - plant.wear_c_kwh / plant.eta_discharge
                if value + 1e-9 < floor:
                    continue
            else:
                value = fit - replacement_cost
                if value + 1e-9 < plant.q2_min_net_arbitrage_margin_c_kwh:
                    continue
            if value > 1e-9:
                scores[(event_idx, sale_idx)] = value
    allocation, _ = _maximum_value_flow(events, sale_slots, scores)
    return allocation


def _best_future_fit_after_q2_allocation(slots: list[Slot], plan: PhysicalPlan,
                                         q2_remaining_kwh: float,
                                         deadline: datetime) -> Optional[float]:
    """Best residual sale price after Q2 has first claim on shared capacity."""
    if not plan.q4_slot_capacity_kwh:
        return None
    by_start = {slot.start: slot for slot in slots}
    candidates = []
    for at, capacity in plan.q4_slot_capacity_kwh:
        slot = by_start.get(at)
        if slot is not None and slot.fit_c_kwh is not None:
            candidates.append((slot.fit_c_kwh, at, capacity))
    candidates.sort(key=lambda item: (-item[0], item[1]))
    remaining = max(0.0, q2_remaining_kwh)
    best = None
    for fit, at, capacity in candidates:
        allocated = min(remaining, capacity)
        remaining -= allocated
        if at > slots[0].start and at <= deadline and capacity - allocated > 1e-9:
            best = fit if best is None else max(best, fit)
    return best


def vo(plant: Plant, slots: list[Slot], *, next_pv_start: int,
       next_pv_end: Optional[int], current_pv_start: int = 0,
       planned_ev: Optional[tuple[datetime,datetime]] = None,
       planned_evs: Optional[tuple[tuple[datetime,datetime],...]] = None,
       ev_schedule_complete: bool = True,
       q2_cycle_complete: Optional[bool] = None) -> PhysicalPlan:
    issues = _valid(plant, slots)
    valid_boundaries=(0<=current_pv_start<=next_pv_start<=len(slots) and
        (next_pv_end is None or next_pv_start<=next_pv_end<=len(slots)))
    if issues or not valid_boundaries:
        empty = Volume(0, None, None, ())
        return PhysicalPlan(empty, 0, 0, empty, 0, empty, 0, 0, None, None,
                            empty, (), None, None, (),
                            tuple(issues or ["invalid_cycle_boundaries"]))
    soc = plant.soc_kwh
    flows: list[Flow] = []
    q1 = 0.0
    q1_first_deficit = None
    q1_deadline = None
    conditional = 0.0
    q3 = 0.0
    q1_curve: list[tuple[datetime, float]] = []
    soc_trace: list[float] = []
    q3_curve: list[tuple[datetime, float]] = []
    q3_total = 0.0
    for i, s in enumerate(slots):
        before = soc
        f = simulate(plant, s, soc_kwh=soc)
        soc = f.soc_end_kwh
        flows.append(f)
        soc_trace.append(soc)
        if i < next_pv_start:
            firm_kw = s.load_kw if s.firm_load_kw is None else max(0, min(s.load_kw, s.firm_load_kw))
            firm_gap = max(0.0, (firm_kw - s.pv_kw) * s.hours)
            firm_grid = min(f.grid_to_load_kwh, firm_gap)
            if firm_grid > 1e-9:
                q1 += firm_grid
                if q1_first_deficit is None:
                    q1_first_deficit = s.start
                # q1.kwh is the total bridge need.  Its single summary
                # deadline therefore describes the last included obligation;
                # cumulative_kwh retains the individual time-phased needs.
                q1_deadline = s.start + timedelta(minutes=s.minutes)
            conditional += max(0.0, s.load_kw - firm_kw) * s.hours
            q1_curve.append((s.start + timedelta(minutes=s.minutes), q1))
            q3_total += f.curtailed_pv_kwh
            q3_curve.append((s.start, q3_total))
    # Q2 is current stored energy beyond the physical need before next PV start.
    current_need, _ = _required_inventory(slots[current_pv_start:next_pv_start], plant)
    # Q2 is a deadline-bearing tranche. If the timestamped bridge ends
    # before the next PV start, there is no proven reset deadline and no
    # discretionary stored-energy sale can be sized from that incomplete
    # window. Keep the energy protected until the boundary is observed.
    q2 = (min(max(0.0, plant.soc_kwh - plant.reserve_kwh),
              max(0.0, plant.soc_kwh - plant.reserve_kwh - current_need))
          if next_pv_start < len(slots) else 0.0)
    next_cycle_complete=(next_pv_end is not None if q2_cycle_complete is None
                         else bool(q2_cycle_complete))
    q4_recovery_available=False
    nxt_deadline=None
    q4_replacement=0.0
    replacement_obligation=None
    q4=0.0
    q4_unavailable_reason=None
    # Q4 qualifies the Q2 inventory that the following solar cycle can restore
    # to the dynamic sell cutoff plus five points. Start from the scheduled
    # dawn reserve after releasing all Q2, capped by the actually projected
    # inventory so the calculation never invents stored energy.
    if not ev_schedule_complete:
        q4_unavailable_reason='a recurring EV occurrence could not be resolved in covered Sydney local time'
    elif q2<=1e-9:
        q4_recovery_available=True
    elif 0 < next_pv_start < len(slots):
        dawn_reserve=_slot_reserve_kwh(plant,slots[next_pv_start])
        inventory_before_release=soc_trace[next_pv_start-1]
        start_soc=min(dawn_reserve,max(0.0,inventory_before_release-q2))
        target_soc=min(plant.capacity_kwh,
            plant.capacity_kwh*min(100.0,plant.normal_sell_cutoff_pct+5.0)/100.0)
        forecast_end=(slots[next_pv_end-1].start+timedelta(minutes=slots[next_pv_end-1].minutes)
                      if next_pv_end is not None and next_pv_start<next_pv_end<=len(slots) else None)
        ev_end_after=None
        if planned_evs is None:
            ev_windows=[] if planned_ev is None else [planned_ev]
        else:
            ev_windows=list(planned_evs)
            if planned_ev is not None and planned_ev not in ev_windows:ev_windows.append(planned_ev)
        dawn_at=slots[next_pv_start].start
        dawn_end=slots[next_pv_end-1].start+timedelta(minutes=slots[next_pv_end-1].minutes) if forecast_end else None
        relevant_ends=[]
        for ev_window in ev_windows:
            if (not isinstance(ev_window,(tuple,list)) or len(ev_window)!=2 or
                    not isinstance(ev_window[0],datetime) or not isinstance(ev_window[1],datetime) or
                    ev_window[1]<=ev_window[0]):
                q4_unavailable_reason='an EV forecast interval is invalid'
                continue
            ev_start,ev_end=ev_window
            if ev_end>dawn_at and (dawn_end is None or ev_start<dawn_end):
                if dawn_end is None or ev_end>dawn_end:
                    q4_unavailable_reason='committed or recurring EV plan ends after the covered tomorrow PV period'
                else:
                    relevant_ends.append(ev_end)
        if relevant_ends:ev_end_after=max(relevant_ends)
        if (start_soc+1e-9>=target_soc and ev_end_after is None and
                (next_pv_end is None or next_pv_start>=next_pv_end)):
            q4_recovery_available=True
        elif q4_unavailable_reason:
            q4_recovery_available=False
        elif (next_pv_end is not None and next_pv_start<next_pv_end<=len(slots)):
            q4_recovery_available,q4_replacement=_q4_recovery_requirement(
                slots[next_pv_start:next_pv_end],plant,start_soc,q2,target_soc,ev_end_after)
            if not q4_recovery_available:
                # Coverage is complete, so this is a resolved zero Q4. Keep
                # Q2 conditional against the actual load displaced by release.
                # Retaining all Q2 is the only possible recovery qualification;
                # if even that cannot reach target, no Q2 is unconditional.
                q4_recovery_available=True
                q4_replacement=q2
        elif not q4_unavailable_reason:
            q4_unavailable_reason='covered tomorrow PV forecast is incomplete before the recovery target is reached'
        if q4_recovery_available:
            q4=min(q2,max(0.0,q2-q4_replacement))
            if next_cycle_complete:
                nxt_deadline=slots[next_pv_end-1].start+timedelta(minutes=slots[next_pv_end-1].minutes)
        if next_pv_end is not None and next_pv_start<next_pv_end<=len(slots):
            replacement_obligation=_q2_grid_load_obligation(
                slots[next_pv_start:next_pv_end],plant,
                min(q2,q4_replacement))
    # Inventory required for the current household service window is a
    # separate optional arbitrage tranche from Q2/Q4. Releasing it means
    # later direct grid-to-load supply; it never implies grid-to-ESS charging.
    load_reserved_obligation = _q2_grid_load_obligation(
        slots[current_pv_start:next_pv_start], plant, current_need)
    if q4 < 1e-6:
        q4 = 0.0
    q2_curve = tuple((slots[i].start,
                      min(q2, max(0.0, soc_trace[i] - _slot_reserve_kwh(plant, slots[i]))))
                     for i in range(current_pv_start, next_pv_start))
    q2_first = next((t for t, volume in q2_curve if volume > 1e-9), None)
    q3_first = next((slot.start for slot, flow in zip(slots[:next_pv_start], flows)
                     if flow.curtailed_pv_kwh > 1e-9), None)
    deadline = (slots[next_pv_start - 1].start +
                timedelta(minutes=slots[next_pv_start - 1].minutes)
                if next_pv_start < len(slots) and next_pv_start else None)
    q3 = q3_total
    # Q4 is the portion safe to monetize before the next PV cycle resets the
    # availability window.  Prices after that reset belong to a later physical
    # tranche and cannot defer this inventory.
    q4_deadline = (slots[next_pv_start].start
                   if q4_recovery_available and current_pv_start < next_pv_start < len(slots) else None)
    q4_slot_capacity = tuple(
        (slots[i].start, _stored_export_capacity_kwh(plant, slots[i]))
        for i in range(current_pv_start, next_pv_start)
    ) if q4_deadline is not None else ()
    q4_capacity_total = sum(capacity for _, capacity in q4_slot_capacity)
    q4_saleable = min(q4, q4_capacity_total) if q4_deadline is not None else 0.0
    q4_curve = []
    q4_cumulative = 0.0
    for at, capacity in q4_slot_capacity:
        q4_cumulative = min(q4_saleable, q4_cumulative + capacity)
        q4_curve.append((at, q4_cumulative))
    q4_first = next((at for at, cumulative in q4_curve if cumulative > 1e-9), None)
    q4_availability = Volume(q4_saleable, q4_first, q4_deadline, tuple(q4_curve))
    return PhysicalPlan(Volume(q1, q1_first_deficit, q1_deadline, tuple(q1_curve)),
                        conditional, q2, Volume(q2, q2_first, deadline, q2_curve),
                        q3, Volume(q3, q3_first, deadline, tuple(q3_curve)),
                        q4_saleable, q4_replacement, nxt_deadline, q4_deadline,
                        q4_availability, q4_slot_capacity,
                        replacement_obligation, load_reserved_obligation,
                        tuple(flows), (), next_cycle_complete,q4_recovery_available,
                        q4_unavailable_reason,bool(ev_schedule_complete))


def _q2_grid_load_obligation(slots: list[Slot], plant: Plant,
                             stored_kwh: float) -> Optional[GridLoadObligation]:
    """Project the later direct grid-to-load service exposed by selling Q2.

    Start the retained path with the modeled Q2 carry above reserve and the
    released path at the same reserve. Only incremental grid-to-load is an
    obligation; it never authorizes a grid charge. Missing/ambiguous physical
    impact produces no discretionary release candidate.
    """
    if stored_kwh <= 1e-9 or not slots:
        return None
    start_floor = _slot_reserve_kwh(plant, slots[0])
    base_soc = min(plant.capacity_kwh, start_floor + stored_kwh)
    released_soc = start_floor
    imports: list[tuple[datetime, float]] = []
    for slot in slots:
        base = simulate(plant, slot, soc_kwh=base_soc)
        released = simulate(plant, slot, soc_kwh=released_soc)
        if (released.unmet_load_kwh > base.unmet_load_kwh + 1e-9 or
                released.grid_to_ess_kwh > base.grid_to_ess_kwh + 1e-9):
            return None
        delta_load = max(0.0, released.grid_to_load_kwh - base.grid_to_load_kwh)
        if delta_load > 1e-9:
            imports.append((slot.start, delta_load))
        base_soc = base.soc_end_kwh
        released_soc = released.soc_end_kwh
    if not imports:
        return None
    return GridLoadObligation(stored_kwh, sum(kwh for _, kwh in imports),
                              imports[0][0], imports[-1][0], tuple(imports))


def _ration_ess_candidate(plant: Plant, slots: list[Slot],
                          current_import_c_kwh: float) -> Optional[Decision]:
    """Use grid for a cheap current load block to retain ESS for dearer load.

    This candidate changes only the current discharge limit.  Future slots
    return to the native baseline limit and are projected chronologically.
    It is accepted only with complete prices for changed service, no worse
    load service, and equal terminal inventory; it never grid-charges ESS.
    """
    if not slots:
        return None
    current = slots[0]
    baseline = simulate(plant, current)
    if baseline.ess_to_load_kwh <= 1e-9:
        return None
    rationed_plant = Plant(**{**plant.__dict__, "discharge_kw": 0.0})
    rationed = simulate(rationed_plant, current)
    added_grid = max(0.0, rationed.grid_to_load_kwh - baseline.grid_to_load_kwh)
    if added_grid <= 1e-9 or rationed.unmet_load_kwh > baseline.unmet_load_kwh + 1e-9:
        return None
    delta_soc = rationed.soc_end_kwh - baseline.soc_end_kwh
    baseline_soc, rationed_soc = baseline.soc_end_kwh, rationed.soc_end_kwh
    incremental_cost = added_grid * current_import_c_kwh
    incremental_wear = max(0.0, (baseline.ess_to_load_kwh - rationed.ess_to_load_kwh) /
                           max(plant.eta_discharge, 1e-9)) * plant.wear_c_kwh
    for slot in slots[1:]:
        base = simulate(plant, slot, soc_kwh=baseline_soc)
        trial = simulate(plant, slot, soc_kwh=rationed_soc)
        if (trial.unmet_load_kwh > base.unmet_load_kwh + 1e-9 or
                trial.grid_to_ess_kwh > base.grid_to_ess_kwh + 1e-9):
            return None
        delta_import = trial.grid_to_load_kwh - base.grid_to_load_kwh
        if abs(delta_import) > 1e-8:
            if slot.import_c_kwh is None or not slot.price_fresh:
                return None
            incremental_cost += delta_import * slot.import_c_kwh
        delta_throughput = ((trial.ess_to_load_kwh - base.ess_to_load_kwh) /
                            max(plant.eta_discharge, 1e-9))
        incremental_wear += delta_throughput * plant.wear_c_kwh
        baseline_soc, rationed_soc = base.soc_end_kwh, trial.soc_end_kwh
    if abs(rationed_soc - baseline_soc) > 1e-7:
        return None
    benefit = -incremental_cost - incremental_wear
    if benefit <= 1e-8:
        return None
    return Decision(Intent.RATION_ESS, -added_grid / current.hours, 0.0,
                    added_grid, current.start + timedelta(minutes=current.minutes),
                    f"Ration ESS for this confirmed low-cost load block; projected net avoided import cost {benefit:.3f} c after later service and wear.",
                    "chronological_grid_to_load_ration", 10.0)


def va(plant: Plant, slots: list[Slot], plan: PhysicalPlan, *,
       confirmed_import_c_kwh: Optional[float] = None,
       confirmed_fit_c_kwh: Optional[float] = None,
       stored_sale_floor_c_kwh: Optional[float] = None) -> Decision:
    """Choose only a current confirmed, physically feasible signed action."""
    if plan.issues or not slots:
        return Decision(Intent.SAFE_FALLBACK, 0, 0, 0, None,
                        "Physical inputs incomplete or invalid; request Self-Consume with zero export.",
                        "physical_input_invalid", 0.0)
    s = slots[0]
    if not s.telemetry_fresh or not s.authority or not s.grid_connected:
        return Decision(Intent.SAFE_FALLBACK, 0, 0, 0, None,
                        "Required telemetry, sole authority, or grid state is invalid; request Self-Consume with zero export.",
                        "telemetry_authority_or_grid_invalid", 0.0)
    if not s.price_fresh:
        return Decision(Intent.SAFE_FALLBACK, 0, 0, 0, None,
                        "Current price is stale; request Self-Consume with zero export.",
                        "confirmed_price_stale", 0.0)
    imp = s.import_c_kwh if confirmed_import_c_kwh is None else confirmed_import_c_kwh
    fit = s.fit_c_kwh if confirmed_fit_c_kwh is None else confirmed_fit_c_kwh
    if not s.confirmed or not s.price_fresh or imp is None or fit is None:
        return Decision(Intent.SAFE_FALLBACK, 0, 0, 0, None,
                        "Current confirmed price unavailable; request Self-Consume with zero export.",
                        "confirmed_price_missing", 0.0)
    if imp < 0 and fit > 0 or fit >= imp:
        return Decision(Intent.SAFE_FALLBACK, 0, 0, 0, None,
                        "Incoherent confirmed price pair; reject both trades and request zero export.",
                        "confirmed_price_pair_incoherent", 0.0)
    floor = (plant.stored_sale_floor_c_kwh if stored_sale_floor_c_kwh is None
             else stored_sale_floor_c_kwh)
    if not (0.0 <= plant.normal_sell_cutoff_pct <= 100.0):
        return Decision(Intent.SAFE_FALLBACK, 0, 0, 0, None,
                        "Normal sell cutoff is invalid; request zero-export fallback.",
                        "normal_sell_cutoff_invalid", 0.0)
    sell_reserve = max(plant.reserve_kwh,
                       plant.capacity_kwh * plant.normal_sell_cutoff_pct / 100.0)
    sell_plant = Plant(**{**plant.__dict__, "reserve_kwh": sell_reserve})
    # A firm requirement may be met now only when current price is no worse
    # than known later confirmed opportunities before its physical deadline.
    if plan.q1_firm_need.kwh > 1e-9:
        later_prices = [x.import_c_kwh for x in slots[1:]
                        if x.import_c_kwh is not None and
                        (plan.q1_firm_need.deadline is None or x.start <= plan.q1_firm_need.deadline)]
        # Direct grid-to-load remains the baseline. Charge only if causal price
        # coverage supports a net advantage after both conversion losses and wear.
        current_end = s.start + timedelta(minutes=s.minutes)
        covered = (plan.q1_firm_need.deadline is not None and
                   plan.q1_firm_need.deadline > current_end and
                   all(x.import_c_kwh is not None and x.price_fresh
                       for x in slots[1:]
                       if x.start <= plan.q1_firm_need.deadline))
        q1_buy = None
        if later_prices and covered:
            later_min = min(later_prices)
            eta_grid = plant.eta_grid_charge or plant.eta_charge
            effective_now = imp / (eta_grid * plant.eta_discharge) + plant.wear_c_kwh
            if effective_now < later_min:
                p = min(plant.charge_kw / eta_grid, plant.pcs_kw, plant.site_import_kw)
                stored_rate = p * eta_grid
                amount = min(plan.q1_firm_need.kwh, stored_rate * s.hours)
                if amount > 1e-9:
                    q1_buy = Decision(
                        Intent.BUY, -p, -stored_rate, amount,
                        plan.q1_firm_need.deadline,
                        "Firm need; current grid charge beats later direct import after losses and wear.")
        # Q1 is a service requirement, not a requirement to retain battery
        # inventory. Permit selling that inventory only if the causal
        # counterfactual shows the later direct grid-to-load service remains
        # cheaper after losses and configured wear. This keeps sell-now / buy-
        # high behavior blocked by the same physical simulation as Q2 trades.
        q1_window = [x for x in slots[1:] if plan.q1_firm_need.deadline is not None
                     and x.start <= plan.q1_firm_need.deadline]
        q1_future_fits = [x.fit_c_kwh for x in q1_window]
        q1_fit_coverage = (plan.q1_firm_need.deadline is not None and
                           all(x.fit_c_kwh is not None for x in q1_window))
        q1_max_kw = min(plant.export_kw,
                        max(0.0, plant.pcs_kw - min(s.pv_kw * plant.eta_pv_to_ac,
                                                    s.load_kw, plant.pcs_kw)))
        q1_pv_export_kw = min(q1_max_kw, max(0.0, s.pv_kw * plant.eta_pv_to_ac -
                                             min(s.pv_kw * plant.eta_pv_to_ac,
                                                 s.load_kw, plant.pcs_kw)))
        q1_sellable = max(0.0, plant.soc_kwh - sell_reserve)
        if (q1_sellable > 1e-9 and q1_fit_coverage and q1_future_fits and
                fit >= floor and fit >= max(q1_future_fits)):
            q1_extra = _profitable_extra_q2_kwh(
                sell_plant, slots, plan, 0.0, q1_sellable,
                q1_pv_export_kw, q1_max_kw,
                deadline=plan.q1_firm_need.deadline)
            if q1_extra > 1e-9:
                q1_ess_kw = min(max(0.0, q1_max_kw - q1_pv_export_kw),
                                plant.discharge_kw,
                                q1_extra * plant.eta_discharge / s.hours)
                q1_grid_kw = min(q1_max_kw, q1_pv_export_kw + q1_ess_kw)
                if q1_grid_kw > 1e-9:
                    return Decision(Intent.SELL, q1_grid_kw, q1_ess_kw,
                                    q1_grid_kw * s.hours,
                                    plan.q1_firm_need.deadline,
                                    "Sell now only when causal later grid-to-load replacement is net profitable after losses and wear.",
                                    "q1_profitable_direct_grid_replacement", q1_grid_kw)
        # Firm Q1 service also competes with holding the same battery energy
        # for a later, more expensive firm load. Evaluate native Grid=Load
        # rationing against Self-Consume before buying into storage. Use the
        # operational reserve on the real plant; the elective stored-sale
        # cutoff must not suppress necessary household service.
        q1_ration = _ration_ess_candidate(plant, slots, imp)
        if q1_ration is not None:
            return q1_ration
        if q1_buy is not None:
            return q1_buy
        release = _release_pv(plant, slots, plan, floor=floor)
        if release is not None:
            return release
        return Decision(Intent.SELF_CONSUME, 0, 0, 0, plan.q1_firm_need.deadline,
                        "Use grid-to-load when needed; no supported charging advantage before the deadline.",
                        "firm_need_wait_for_grid_to_load")
    # Rebuild the complete current/future sale allocation in one shared
    # constrained economic ledger. Q4, conditional Q2 and load-reserved
    # inventory compete for the same slot capacities and are valued against
    # their own physical deadlines and replacement obligations.
    allocation = _economic_sale_allocation(
        sell_plant, slots, plan, sell_reserve, floor,
        current_fit_c_kwh=fit)
    current_by_tranche = {
        tranche: amounts.get(s.start, 0.0)
        for tranche, amounts in allocation.items()
    }
    current_internal = sum(current_by_tranche.values())
    if current_internal > 1e-9:
        pv_to_load_kw = min(s.pv_kw * plant.eta_pv_to_ac,
                            s.load_kw, plant.pcs_kw)
        max_kw = min(plant.export_kw,
                     max(0.0, plant.pcs_kw - pv_to_load_kw))
        pv_export_kw = min(max_kw,
                           max(0.0, s.pv_kw * plant.eta_pv_to_ac -
                               pv_to_load_kw))
        ess_kw = min(max(0.0, max_kw - pv_export_kw),
                     plant.discharge_kw,
                     current_internal * plant.eta_discharge / s.hours)
        grid_kw = min(max_kw, pv_export_kw + ess_kw)
        if grid_kw > 1e-9:
            active = [name for name, amount in current_by_tranche.items()
                      if amount > 1e-9]
            reason = ("load_reserved_direct_grid_replacement"
                      if "load_reserved" in active else
                      ("q2_replacement_cost_positive"
                       if plan.q2_replacement_obligation is not None
                       else "q2_surplus_sale") if "q2" in active else
                      "q4_best_supported_sell")
            deadline = min((plan.load_reserved_obligation.deadline
                            if "load_reserved" in active and
                            plan.load_reserved_obligation else None,
                            plan.q2_availability.deadline if "q2" in active else None,
                            plan.q4_deadline if "q4" in active else None),
                           key=lambda value: value or datetime.max.replace(tzinfo=s.start.tzinfo))
            return Decision(Intent.SELL, grid_kw, ess_kw,
                            grid_kw * s.hours, deadline,
                            "Execute the first tranche from the shared net-value allocation; re-evaluate with the next confirmed five-minute price and measured state.",
                            reason, grid_kw,
                            current_by_tranche.get("load_reserved", 0.0))
    ration = _ration_ess_candidate(sell_plant, slots, imp)
    if ration is not None:
        return ration
    release = _release_pv(plant, slots, plan, floor=floor)
    if release is not None:
        return release
    return Decision(Intent.SELF_CONSUME, 0, 0, 0, None,
                    "No current action beats feasible waiting or Self-Consume on supported net value.",
                    "neutral_no_supported_economic_action")


def _q4_slot_selected(slot_capacity_kwh: tuple[tuple[datetime, float], ...],
                      slots: list[Slot], deadline: Optional[datetime],
                      volume_kwh: float) -> bool:
    """Rank Q4's finite stored-energy tranche over feasible slots before reset.

    Capacity is limited by the shared export cap, PCS headroom after serving
    load and direct PV export, and the ESS discharge rate.  A later better
    price defers the current slot only when the remaining higher-priced slots
    can physically clear the whole Q4 tranche before its deadline.
    """
    if not slots:
        return False
    return _q4_slot_allocations(slots, slot_capacity_kwh, deadline,
                                volume_kwh).get(slots[0].start, 0.0) > 1e-9


def _q4_slot_allocations(slots: list[Slot],
                         slot_capacity_kwh: tuple[tuple[datetime, float], ...],
                         deadline: Optional[datetime],
                         volume_kwh: float) -> dict[datetime, float]:
    """Allocate Q4 once across shared export capacity, best FIT first."""
    if deadline is None or volume_kwh <= 1e-9:
        return {}
    capacity_by_time = dict(slot_capacity_kwh)
    candidates = []
    for index, slot in enumerate(slots):
        if slot.start >= deadline or slot.fit_c_kwh is None:
            continue
        capacity = capacity_by_time.get(slot.start, 0.0)
        if capacity > 1e-9:
            candidates.append((slot.fit_c_kwh, index, slot.start, capacity))
    candidates.sort(key=lambda item: (-item[0], item[1]))
    allocations = {}
    remaining = volume_kwh
    for _, _, at, capacity in candidates:
        selected = min(remaining, capacity)
        if selected > 1e-9:
            allocations[at] = selected
            remaining -= selected
        if remaining <= 1e-9:
            break
    return allocations


def _release_pv(plant: Plant, slots: list[Slot], plan: PhysicalPlan,
                *, floor: float) -> Optional[Decision]:
    """Pause charging only when configured curtailment policy supports it.

    Unstoreable PV is exported passively by valid neutral Self-Consume. This
    deliberate intent applies only to stored PV whose charge is diverted to
    avoid forecast curtailment later in the cycle.
    """
    threshold = plant.curtailment_threshold_c_kwh
    if (threshold is None or not plan.flows or not slots or
            slots[0].fit_c_kwh is None or slots[0].fit_c_kwh < threshold):
        return None
    slot = slots[0]
    make_room_dc_kwh = 0.0
    # If PV would be stored now but the same forecast cycle later curtails PV,
    # divert only that backed volume and only when the current FIT beats every
    # supported later FIT. Verify the diverted inventory does not add grid
    # import before the next PV start.
    cycle_deadline = plan.q2_availability.deadline
    cycle_end = next((i for i, future in enumerate(slots)
                      if cycle_deadline is not None and future.start > cycle_deadline),
                     len(slots))
    later_curtail = sum(f.curtailed_pv_kwh for f in plan.flows[1:cycle_end])
    later_fit = [x.fit_c_kwh for x in slots[1:] if x.fit_c_kwh is not None]
    full_fit_coverage = len(later_fit) == max(0, len(slots) - 1)
    if (plan.flows[0].pv_to_ess_kwh > 1e-9 and later_curtail > 1e-9 and
            full_fit_coverage and later_fit and slot.fit_c_kwh >= max(later_fit)):
        make_room_dc_kwh = min(plan.flows[0].pv_to_ess_kwh, later_curtail)
        request_kw = min(plant.export_kw,
                         max(0.0, plant.pcs_kw - min(slot.pv_kw * plant.eta_pv_to_ac,
                                                      slot.load_kw, plant.pcs_kw)),
                         make_room_dc_kwh * plant.eta_pv_to_ac / slot.hours)
        trial = simulate(plant, slot, export_request_kw=request_kw,
                         allow_ess_export=False)
        candidate_soc = trial.soc_end_kwh
        for i in range(1, cycle_end):
            baseline = plan.flows[i]
            candidate = simulate(plant, slots[i], soc_kwh=candidate_soc)
            if (candidate.grid_to_load_kwh > baseline.grid_to_load_kwh + 1e-9 or
                    candidate.unmet_load_kwh > baseline.unmet_load_kwh + 1e-9):
                make_room_dc_kwh = 0.0
                break
            candidate_soc = candidate.soc_end_kwh
    release_dc_kwh = make_room_dc_kwh
    if release_dc_kwh <= 1e-9:
        return None
    available_pv_export_kw = release_dc_kwh * plant.eta_pv_to_ac / slot.hours
    pv_to_load_kw = min(slot.pv_kw * plant.eta_pv_to_ac,
                        slot.load_kw, plant.pcs_kw)
    export_headroom_kw = min(plant.export_kw,
                             max(0.0, plant.pcs_kw - pv_to_load_kw))
    export_kw = min(available_pv_export_kw, export_headroom_kw)
    quantity = export_kw * slot.hours
    if quantity <= 1e-9:
        return None
    return Decision(Intent.RELEASE_PV, export_kw, 0.0, quantity, slot.start,
                    "Release curtailed or safely replaceable PV at the current confirmed value; preserve ESS discharge.",
                    "q3_release_to_make_room" if make_room_dc_kwh > 1e-9 else "q3_release_curtailed_pv",
                    export_kw)


def _profitable_extra_q2_kwh(plant: Plant, slots: list[Slot], plan: PhysicalPlan,
                             q4_internal_kwh: float, extra_internal_kwh: float,
                             pv_export_kw: float, max_grid_kw: float,
                             *, deadline: Optional[datetime] = None) -> float:
    """Return Q2 volume only after direct-import replacement and net-margin proof."""
    if (extra_internal_kwh <= 1e-9 or len(slots) < 2 or not plan.flows or
            slots[0].fit_c_kwh is None):
        return 0.0
    slot = slots[0]
    h = slot.hours
    available_internal = min(extra_internal_kwh,
        max(0.0, max_grid_kw - pv_export_kw) * h / plant.eta_discharge)
    if available_internal <= 1e-9:
        return 0.0
    base_internal = min(q4_internal_kwh,
                        max(0.0, plant.soc_kwh - plant.reserve_kwh))
    base_ess_kw = min(max(0.0, max_grid_kw - pv_export_kw), plant.discharge_kw,
                      base_internal * plant.eta_discharge / h)
    base_request = min(max_grid_kw, pv_export_kw + base_ess_kw)
    candidate_ess_kw = min(max(0.0, max_grid_kw - pv_export_kw), plant.discharge_kw,
                           (base_internal + available_internal) * plant.eta_discharge / h)
    candidate_request = min(max_grid_kw, pv_export_kw + candidate_ess_kw)
    if candidate_request <= base_request + 1e-9:
        return 0.0
    base = simulate(plant, slot, export_request_kw=base_request)
    candidate = simulate(plant, slot, export_request_kw=candidate_request)
    extra_export_kwh = max(0.0, candidate.grid_export_kwh - base.grid_export_kwh)
    if extra_export_kwh <= 1e-9:
        return 0.0
    extra_revenue = extra_export_kwh * slot.fit_c_kwh / 100
    extra_wear_kwh = ((candidate.ess_to_export_kwh - base.ess_to_export_kwh) /
                      plant.eta_discharge)
    extra_import_cost = 0.0
    base_soc, candidate_soc = base.soc_end_kwh, candidate.soc_end_kwh
    base_throughput = ((base.pv_to_ess_kwh * plant.eta_charge) +
                       (base.grid_to_ess_kwh * (plant.eta_grid_charge or plant.eta_charge)) +
                       (base.ess_to_load_kwh + base.ess_to_export_kwh) / plant.eta_discharge)
    candidate_throughput = ((candidate.pv_to_ess_kwh * plant.eta_charge) +
                            (candidate.grid_to_ess_kwh * (plant.eta_grid_charge or plant.eta_charge)) +
                            (candidate.ess_to_load_kwh + candidate.ess_to_export_kwh) / plant.eta_discharge)
    extra_wear_kwh = candidate_throughput - base_throughput
    for future in slots[1:]:
        if deadline is not None and future.start > deadline:
            break
        b = simulate(plant, future, soc_kwh=base_soc)
        c = simulate(plant, future, soc_kwh=candidate_soc)
        if c.unmet_load_kwh > b.unmet_load_kwh + 1e-9:
            return 0.0
        delta_import = max(0.0, c.grid_to_load_kwh + c.grid_to_ess_kwh -
                           b.grid_to_load_kwh - b.grid_to_ess_kwh)
        if c.grid_to_ess_kwh > b.grid_to_ess_kwh + 1e-9:
            # This branch values later grid-to-load service only. It does not
            # grant permission for speculative grid charging.
            return 0.0
        if delta_import > 1e-9:
            if future.import_c_kwh is None or not future.price_fresh:
                return 0.0
            extra_import_cost += delta_import * future.import_c_kwh / 100
        base_soc, candidate_soc = b.soc_end_kwh, c.soc_end_kwh
        base_throughput = ((b.pv_to_ess_kwh * plant.eta_charge) +
                           (b.grid_to_ess_kwh * (plant.eta_grid_charge or plant.eta_charge)) +
                           (b.ess_to_load_kwh + b.ess_to_export_kwh) / plant.eta_discharge)
        candidate_throughput = ((c.pv_to_ess_kwh * plant.eta_charge) +
                                (c.grid_to_ess_kwh * (plant.eta_grid_charge or plant.eta_charge)) +
                                (c.ess_to_load_kwh + c.ess_to_export_kwh) / plant.eta_discharge)
        extra_wear_kwh += candidate_throughput - base_throughput
    net_value = extra_revenue - extra_import_cost - extra_wear_kwh * plant.wear_c_kwh / 100
    net_margin_c_kwh_exported = net_value * 100 / extra_export_kwh
    if net_margin_c_kwh_exported + 1e-9 < plant.q2_min_net_arbitrage_margin_c_kwh:
        return 0.0
    return available_internal if net_value > 1e-9 else 0.0


def decide(plant: Plant, slots: list[Slot], *, next_pv_start: int,
           next_pv_end: Optional[int],
           planned_ev: Optional[tuple[datetime,datetime]] = None,
           planned_evs: Optional[tuple[tuple[datetime,datetime],...]] = None,
           ev_schedule_complete: bool = True,
           q2_cycle_complete: Optional[bool] = None) -> tuple[PhysicalPlan, Decision]:
    p = vo(plant, slots, next_pv_start=next_pv_start, next_pv_end=next_pv_end,
           planned_ev=planned_ev,planned_evs=planned_evs,
           ev_schedule_complete=ev_schedule_complete,
           q2_cycle_complete=q2_cycle_complete)
    return p, va(plant, slots, p)
