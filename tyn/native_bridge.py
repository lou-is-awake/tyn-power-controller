"""Offline translation from the clean Vo/Va intent to native EMS profiles.

This module has no HA/Supervisor transport and performs no writes. A separate
verified single-owner executor must validate/read back any mapped control.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from typing import Optional

from engine import Decision, Intent


@dataclass(frozen=True)
class NativeIntent:
    profile: str
    export_limit_kw: float
    grid_import_limit_kw: Optional[float] = None
    ess_charge_limit_kw: Optional[float] = None
    ess_discharge_limit_kw: Optional[float] = None
    reason_code: str = ""
    explanation: str = ""
    actuation_authorized: bool = False


SAFE = NativeIntent(
    profile="Maximum Self-consumption",
    export_limit_kw=0.0,
    reason_code="safe_fallback_or_disarmed",
    explanation="No actuator command: default disarmed; safe profile and zero export requested.",
)


def _valid_decision(decision: object) -> bool:
    if not isinstance(decision, Decision) or not isinstance(decision.intent, Intent):
        return False
    nums = (decision.grid_kw, decision.ess_kw, decision.quantity_kwh,
            decision.export_limit_kw, decision.load_reserved_stored_kwh)
    if any(x is not None and (isinstance(x, bool) or not isinstance(x, (int, float))
                              or not isfinite(float(x))) for x in nums):
        return False
    if decision.quantity_kwh < 0 or decision.load_reserved_stored_kwh < 0:
        return False
    if decision.export_limit_kw is None or not 0 <= decision.export_limit_kw <= 10:
        return False
    if decision.intent == Intent.BUY and (decision.grid_kw > 0 or decision.ess_kw > 0):
        return False
    if decision.intent == Intent.SELL and (decision.grid_kw < 0 or decision.ess_kw < 0):
        return False
    if decision.intent in (Intent.SELF_CONSUME, Intent.SAFE_FALLBACK, Intent.REVIEW):
        if abs(decision.grid_kw) > 1e-9 or abs(decision.ess_kw) > 1e-9:
            return False
    if decision.intent == Intent.RELEASE_PV and (
            decision.grid_kw < 0 or abs(decision.ess_kw) > 1e-9):
        return False
    if decision.intent == Intent.RATION_ESS and (
            decision.grid_kw > 0 or abs(decision.ess_kw) > 1e-9):
        return False
    return True


def to_native_intent(decision: object, *, armed: bool = False) -> NativeIntent:
    """Map one current Vo/Va intent; never produces an actuator write."""
    if not armed or not _valid_decision(decision):
        return SAFE
    assert isinstance(decision, Decision)
    common = dict(reason_code=decision.reason_code,
                  explanation=decision.explanation,
                  actuation_authorized=False)
    if decision.intent == Intent.SELF_CONSUME:
        return NativeIntent("Maximum Self-consumption", 10.0, **common)
    if decision.intent in (Intent.SAFE_FALLBACK, Intent.REVIEW):
        return NativeIntent("Maximum Self-consumption", 0.0, **common)
    if decision.intent == Intent.BUY:
        return NativeIntent("Charging – PV First", 0.0,
                            grid_import_limit_kw=abs(decision.grid_kw),
                            ess_charge_limit_kw=abs(decision.ess_kw), **common)
    if decision.intent == Intent.SELL:
        # ess_kw is the battery contribution to net grid export, not the
        # total ESS discharge needed to serve the house as well. Preserve the
        # independent grid-point export limit and the configured ESS ceiling.
        return NativeIntent("Discharging – PV First",
                            min(10.0, decision.export_limit_kw), **common)
    if decision.intent == Intent.RELEASE_PV:
        return NativeIntent("Maximum Self-consumption",
                            min(10.0, decision.export_limit_kw),
                            ess_charge_limit_kw=0.0, **common)
    if decision.intent == Intent.RATION_ESS:
        return NativeIntent("Maximum Self-consumption", 10.0,
                            ess_discharge_limit_kw=max(0.0, decision.ess_kw),
                            **common)
    return SAFE


def normalize_total_load_kw(value_kw: float, *, auxiliary_w: float,
                            includes_auxiliary: bool) -> float:
    """Add the explicit plant auxiliary allowance at most once."""
    for value in (value_kw, auxiliary_w):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(float(value)):
            raise ValueError("load boundary values must be finite numbers")
    if value_kw < 0 or auxiliary_w < 0:
        raise ValueError("load boundary values must be nonnegative")
    return float(value_kw) if includes_auxiliary else float(value_kw) + float(auxiliary_w) / 1000.0


def require_net_plant_pv_kw(value_kw: float, *, boundary: str) -> float:
    """Require the documented Plant-net PV boundary; never apply a second derate."""
    if boundary != "plant_net":
        raise ValueError("PV boundary must be explicitly plant_net")
    if isinstance(value_kw, bool) or not isinstance(value_kw, (int, float)) or not isfinite(float(value_kw)) or value_kw < 0:
        raise ValueError("PV must be a finite nonnegative kW value")
    return float(value_kw)
