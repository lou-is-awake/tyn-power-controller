"""Small deterministic helpers for synthetic engine tests; no replay-data loader."""
from bisect import bisect_right
from datetime import timedelta

def selected_value(snapshot, target):
    if snapshot is None:
        return None, None
    _, times, values, source, cadence = snapshot
    at = bisect_right(times, target) - 1
    if at < 0 or cadence is None or target >= times[at] + timedelta(seconds=cadence):
        return None, source
    return values[at], source

def issued_fit_value(vintage, target):
    if vintage is None or not vintage["points"]:
        return None
    points = vintage["points"]
    offsets = [x[0] for x in points]
    offset = int((target - vintage["slot"]).total_seconds() // 60)
    at = bisect_right(offsets, offset) - 1
    if at < 0:
        return None
    valid_until = offsets[at + 1] if at + 1 < len(offsets) else (
        offsets[-1] + offsets[-1] - offsets[-2] if len(offsets) >= 2 else None)
    return None if valid_until is None or offset >= valid_until else points[at][1]

def equal_energy_delta(cash_delta, terminal_soc_delta_kwh, import_aud_kwh, eta_grid_charge):
    """Credit terminal-energy surplus and debit terminal-energy deficit."""
    return cash_delta + terminal_soc_delta_kwh * import_aud_kwh / eta_grid_charge

def find_cycle_boundaries(slots):
    pvs = [s.pv_kw for s in slots]
    eps = 0.02
    def sustained(start, predicate):
        for i in range(start, len(pvs) - 1):
            if predicate(pvs[i]) and predicate(pvs[i + 1]):
                return i
        return None
    if pvs[0] > eps:
        zero = sustained(1, lambda p: p <= eps)
        next_start = sustained(zero + 2, lambda p: p > eps) if zero is not None else None
    else:
        next_start = sustained(0, lambda p: p > eps)
    if next_start is None:
        return len(pvs), len(pvs), False
    next_end = sustained(next_start + 1, lambda p: p <= eps)
    return (next_start, len(pvs), False) if next_end is None else (next_start, next_end, True)

def scheduled_value(events, now, default):
    """Return the latest value from a supplied synthetic timestamp schedule."""
    eligible = [(at, value) for at, value in events if at <= now]
    return max(eligible, key=lambda item: item[0])[1] if eligible else default
