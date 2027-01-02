"""Offline ingress dashboard for the TYN Power Controller app-owned state/action boundary.

The module renders the UI and accepts only enumerated app actions. It never
accepts entity IDs, service names, URLs, register names, or HA payloads.
"""
from __future__ import annotations
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Mapping
import sqlite3
import json, hmac, re, secrets
from dataclasses import asdict, replace, dataclass
from copy import deepcopy
from datetime import datetime
from zoneinfo import ZoneInfo
from math import isfinite, ceil
from host import value
from runtime import stamp

def va_status_projection(record, timing, signal, preview, now, zone,
                         previous_record=None, previous_timing=None):
    """Project the latest Va outcome without conflating it with executor state.

    Resolver records and their timing are the authoritative evidence that Va
    completed. A current self-consumption profile alone is never promoted to a
    Va result. This is presentation-only; it does not authorize dispatch.
    """
    current_slot=int(float(now)//300)*300
    try:timing_slot=datetime.fromisoformat(str((timing or {}).get('slot_start'))).timestamp()
    except (TypeError,ValueError,OverflowError):timing_slot=None
    try:signal_slot=float(getattr(signal,'slot',None))
    except (TypeError,ValueError,OverflowError):signal_slot=None
    confirmed=(getattr(signal,'confirmed',None) is True and not getattr(signal,'fault',True)
               and signal_slot==current_slot and float(now)<signal_slot+float(getattr(signal,'duration',0)))
    waiting_pair=(getattr(signal,'confirmed',None) is False and not getattr(signal,'fault',True)
                  and getattr(signal,'polling',False) and signal_slot==current_slot)
    same_resolve=timing_slot is not None and int(timing_slot)==current_slot
    timing_status=(timing or {}).get('status')
    decision=(record.get('decision') or {}) if isinstance(record,dict) else {}
    raw_intent=decision.get('intent') if isinstance(decision,dict) else None
    action=getattr(raw_intent,'value',raw_intent)
    reason=(decision.get('reason_code') or decision.get('explanation')) if isinstance(decision,dict) else None
    if not reason and isinstance(record,dict):reason=record.get('reason_code') or record.get('reason')
    va_record=(record.get('va') or {}) if isinstance(record,dict) else {}
    if action is None and isinstance(record,dict):action=record.get('action')
    evaluated_at=(timing or {}).get('completed_at')
    slot_start=(timing or {}).get('slot_start')
    slot_end=None
    if ((preview or {}).get('status')=='available' and (preview or {}).get('kind')=='exception'
            and ((timing or {}).get('read_only') is True or not record)):
        return {'status':'not_applicable','current':False,'label':'Exception-only preview · Va not applicable',
                'action':None,'reason':(preview or {}).get('reason') or 'This preview is outside Vo/Va.',
                'slot_start':None,'slot_end':None,'evaluated_at':None,'previous':None,'source':'read_only_preview'}
    if same_resolve:slot_end=datetime.fromtimestamp(current_slot+300,zone).isoformat()
    def previous():
        old_record=previous_record if isinstance(previous_record,dict) else record
        old_timing=previous_timing if isinstance(previous_timing,dict) else timing
        if not isinstance(old_record,dict):return None
        try:old_slot=datetime.fromisoformat(str(old_timing.get('slot_start'))).timestamp()
        except (TypeError,ValueError,OverflowError):old_slot=None
        old_decision=old_record.get('decision') or {}
        old_intent=old_decision.get('intent') if isinstance(old_decision,dict) else None
        old_action=getattr(old_intent,'value',old_intent)
        old_reason=(old_decision.get('reason_code') or old_decision.get('explanation')) if isinstance(old_decision,dict) else None
        old_reason=old_reason or old_record.get('reason_code') or old_record.get('reason')
        # A new unresolved resolver row can overwrite the timing record while
        # leaving the last completed decision in memory. Keep it visibly old;
        # if its original completion time was not retained, say so instead of
        # borrowing the timestamp of the unresolved attempt.
        if old_slot is not None and old_slot>current_slot:return None
        if old_slot is not None and old_slot==current_slot:
            if not (old_timing is timing and timing_status!='vova_complete'):
                return None
            old_slot=None
        if old_slot is None and not (timing_slot==current_slot and timing_status!='vova_complete'):
            return None
        old_completed=(old_timing or {}).get('completed_at') if old_slot is not None else None
        return {'action':old_action,'reason':old_reason,
                'slot_start':(old_timing or {}).get('slot_start') if old_slot is not None else None,
                'evaluated_at':old_completed,'status':'historical',
                'timestamp_unavailable':old_completed is None}
    if confirmed and same_resolve:
        if (timing_status=='vova_complete' and
                (timing or {}).get('read_only') is not True and
                isinstance(record,dict)):
            stage=va_record.get('status')
            if stage in ('complete','ineligible') or isinstance(record.get('decision'),dict):
                label='Neutral self-consumption' if str(action).upper()=='SELF_CONSUME' else str(action or 'Va evaluated').replace('_',' ').title()
                if str(action).upper()=='SAFE_FALLBACK':label='SAFE fallback · no economic action'
                return {'status':'evaluated','current':True,'label':label,'action':action,
                        'reason':reason or 'Va completed for the current confirmed price slot.',
                        'slot_start':slot_start,'slot_end':slot_end,'evaluated_at':evaluated_at,
                        'previous':None,'source':'executor'}
            return {'status':'blocked','current':False,'label':'Va blocked · decision record incomplete',
                    'action':None,'reason':'The current resolver timing completed without a valid Va record.',
                    'slot_start':slot_start,'slot_end':slot_end,'evaluated_at':evaluated_at,
                    'previous':previous(),'source':'none'}
        if timing_status in ('blocked_before_vova','error'):
            return {'status':'blocked','current':False,'label':'Va blocked · current inputs or physical forecast unavailable',
                    'action':None,'reason':'The current confirmed slot did not pass the resolver input/physical checks.',
                    'slot_start':slot_start,'slot_end':slot_end,'evaluated_at':evaluated_at,
                    'previous':previous(),'source':'none'}
        if timing_status=='exception_or_guard':
            return {'status':'not_applicable','current':False,'label':'Va not evaluated · protected exception or guard path',
                    'action':None,'reason':'The current slot took an executor exception/guard path outside Vo/Va.',
                    'slot_start':slot_start,'slot_end':slot_end,'evaluated_at':evaluated_at,
                    'previous':previous(),'source':'executor_guard'}
        return {'status':'pending_evaluation','current':False,'label':'Confirmed Amber · Va evaluation pending',
                'action':None,'reason':'A coherent pair is current; no completed Va record exists for this slot yet.',
                'slot_start':datetime.fromtimestamp(current_slot,zone).isoformat(),
                'slot_end':slot_end,'evaluated_at':None,'previous':previous(),'source':'none'}
    if waiting_pair or (timing_status=='vo_complete_va_waiting' and same_resolve):
        return {'status':'pending_price','current':False,'label':'Waiting for confirmed Amber pair',
                'action':None,'reason':'Physical Vo may be ready, but this interval has no coherent confirmed price pair.',
                'slot_start':datetime.fromtimestamp(current_slot,zone).isoformat(),
                'slot_end':datetime.fromtimestamp(current_slot+300,zone).isoformat(),
                'evaluated_at':None,'previous':previous(),'source':'none'}
    if confirmed:
        return {'status':'pending_evaluation','current':False,'label':'Confirmed Amber · Va evaluation pending',
                'action':None,'reason':'A coherent pair is current; the resolver has not completed this slot.',
                'slot_start':datetime.fromtimestamp(current_slot,zone).isoformat(),
                'slot_end':datetime.fromtimestamp(current_slot+300,zone).isoformat(),
                'evaluated_at':None,'previous':previous(),'source':'none'}
    if getattr(signal,'fault',False):
        return {'status':'blocked','current':False,'label':'Current Amber pair invalid or contradictory',
                'action':None,'reason':'No current coherent confirmed import/FiT pair is available.',
                'slot_start':None,'slot_end':None,'evaluated_at':None,'previous':previous(),'source':'none'}
    if (preview or {}).get('kind')=='exception':
        return {'status':'not_applicable','current':False,'label':'Exception-only preview · Va not applicable',
                'action':None,'reason':(preview or {}).get('reason') or 'This preview is outside Vo/Va.',
                'slot_start':None,'slot_end':None,'evaluated_at':None,'previous':previous(),'source':'read_only_preview'}
    if (preview or {}).get('kind')=='vo_only' or (preview or {}).get('status')=='physical_only':
        return {'status':'pending_price','current':False,'label':'Physical Vo ready · waiting for confirmed Amber',
                'action':None,'reason':(preview or {}).get('reason') or 'Va waits for a current confirmed pair.',
                'slot_start':slot_start,'slot_end':None,'evaluated_at':None,'previous':previous(),'source':'read_only_preview'}
    if (preview or {}).get('status')=='unavailable':
        return {'status':'missing_data','current':False,'label':'Va unavailable · required input missing',
                'action':None,'reason':(preview or {}).get('reason') or 'Current required data is unavailable.',
                'slot_start':None,'slot_end':None,'evaluated_at':None,'previous':previous(),'source':'none'}
    if previous():
        p=previous();past_label='Previous decision · '+str(p.get('action') or 'Va result').replace('_',' ').title()
        return {'status':'previous','current':False,'label':past_label,'action':p.get('action'),
                'reason':p.get('reason'),'slot_start':p.get('slot_start'),'slot_end':None,
                'evaluated_at':p.get('evaluated_at'),'previous':p,'source':'executor'}
    return {'status':'unresolved','current':False,'label':'No current Va evaluation',
            'action':None,'reason':'No current pair or completed decision record is available.',
            'slot_start':None,'slot_end':None,'evaluated_at':None,'previous':None,'source':'none'}

ACTION_KEYS = {
    "arm": (), "release": (), "sim_step": (),
    "ac_control": ("mode", "enabled"), "ac_weather_refresh": (),
    "ac_manual_override": ("mode", "enabled"), "manual_dispatch": ("mode",),
    "ev_plan_stage": ("method", "start_iso", "start_soc", "target_soc", "duration_hours", "stage_token"),
    "ev_plan_commit": ("draft_token",), "ev_plan_cancel": ("stage_token",),
    "backup_glide": ("enabled", "blocks", "draft_token"), "sell_cutoff": ("soc", "draft_token"),
    "settings_stage": ("key", "value", "draft_token"),
    "settings_apply": ("draft_token",), "settings_restore": ("draft_token",),
    "pv_model": ("shading", "adaptive", "draft_token"),
}


@dataclass(frozen=True)
class ActionReply:
    """A completed synchronous operation with explicit execution evidence."""
    status: int
    body: dict


class DraftConflict(RuntimeError):
    """The submitted dashboard draft was built from an obsolete token."""


class ActionPending(RuntimeError):
    """An action was requested but its required device state is unverified."""
    def __init__(self, message, body):
        super().__init__(message)
        self.body=body


def _curtailment_value(value):
    """Validate the same nonnegative cent increments as the Settings input."""
    if type(value) not in (int, float) or not isfinite(float(value)) or value < 0:
        raise ValueError("Curtailment threshold must be a finite nonnegative AUD/kWh value")
    cents=float(value)*100
    if not isfinite(cents) or abs(cents-round(cents))>1e-8:
        raise ValueError("Curtailment threshold must use $0.01 increments")
    return round(float(value),2)


def _valid_payload_inner(action: str, payload: object) -> bool:
    if action not in ACTION_KEYS or not isinstance(payload, dict): return False
    keys=set(payload)
    if action in {"ev_plan_stage","ev_plan_commit","ev_plan_cancel"}:
        token_key={"ev_plan_stage":"stage_token","ev_plan_commit":"draft_token",
                   "ev_plan_cancel":"stage_token"}[action]
        expected=set(ACTION_KEYS[action])
        # Let missing EV draft tokens reach the handler so it can return the
        # same explicit 409 conflict as an obsolete token, without mutating.
        if keys not in (expected,expected-{token_key}):return False
    elif keys != set(ACTION_KEYS[action]): return False
    if action in {"backup_glide","sell_cutoff","settings_stage","settings_apply","settings_restore","pv_model"}:
        token=payload.get("draft_token")
        if not isinstance(token,str) or not re.fullmatch(r"[A-Za-z0-9_-]{24,128}",token):return False
    if action in {"ac_control","ac_manual_override"}: return payload["mode"] in {"heat", "cool", "sustain"} and type(payload["enabled"]) is bool
    if action == "manual_dispatch": return payload["mode"] in {"auto","self","standby","charge_pv","export_pv"}
    if action == "ev_plan_stage":
        try:
            start=datetime.fromisoformat(payload["start_iso"])
            if not isinstance(payload["start_iso"],str) or start.utcoffset() is None or payload["method"] not in {"SOC","Duration"}:return False
            if payload["method"]=="SOC":return all(type(payload[k]) in (int,float) and isfinite(float(payload[k])) for k in ("start_soc","target_soc")) and 0<=payload["start_soc"]<payload["target_soc"]<=100 and payload["duration_hours"] is None
            return payload["start_soc"] is None and payload["target_soc"] is None and type(payload["duration_hours"]) in (int,float) and isfinite(float(payload["duration_hours"])) and 0<float(payload["duration_hours"])<=24
        except (TypeError,ValueError,OverflowError): return False
    if action == "backup_glide":
        blocks=payload["blocks"]
        return (type(payload["enabled"]) is bool and isinstance(blocks,list) and len(blocks)<=3
            and all(isinstance(b,dict) and set(b)=={"start_local","reserve_soc"}
                and isinstance(b["start_local"],str) and re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]",b["start_local"])
                and type(b["reserve_soc"]) in (int,float) and 2<=b["reserve_soc"]<=40 for b in blocks))
    if action == "sell_cutoff": return type(payload["soc"]) in (int, float) and 0 <= payload["soc"] <= 100
    if action == "settings_stage":
        if not isinstance(payload["key"],str) or payload["key"] not in {"spike_threshold", "negative_import_threshold", "curtailment_threshold", "reserve_blocks", "sell_cutoff", "ac_cutoff_minutes", "ac_schedule_rules", "ev_schedule_rules", "charger_a", "ev_factor", "kwh_per_soc"}: return False
        if payload["key"]=="reserve_blocks":
            blocks=payload["value"]
            return isinstance(blocks,list) and len(blocks)==3 and all(isinstance(b,dict) and set(b)=={"start_local","reserve_soc"}
                and isinstance(b["start_local"],str) and re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]",b["start_local"])
                and type(b["reserve_soc"]) in (int,float) and 2<=b["reserve_soc"]<=40 for b in blocks)
        if payload["key"]=="ac_schedule_rules": return isinstance(payload["value"],list) and len(payload["value"])<=20
        if payload["key"]=="ev_schedule_rules":
            NativeDashboardRuntime._ev_schedule_parse(payload["value"])
            return True
        if payload["key"]=="curtailment_threshold":
            _curtailment_value(payload["value"])
            return True
        if payload["key"]=="sell_cutoff":
            v=payload["value"]
            return type(v) in (int,float) and isfinite(float(v)) and 0<=float(v)<=100
        if payload["key"] in {"charger_a","ev_factor","kwh_per_soc"}:
            v=payload["value"]
            return type(v) in (int,float) and isfinite(float(v)) and ((1<=v<=40) if payload["key"]=="charger_a" else (.9<=v<=1) if payload["key"]=="ev_factor" else (0.1<=v<=5))
        if type(payload["value"]) is bool: return False
        try:
            v=float(payload["value"])
            if not __import__('math').isfinite(v): return False
            return 0<=v<1440 and v.is_integer() if payload["key"]=="ac_cutoff_minutes" else True
        except (TypeError,ValueError,OverflowError): return False
    if action == "pv_model": return type(payload["shading"]) is bool and type(payload["adaptive"]) is bool
    return True


def _valid_payload(action: str, payload: object) -> bool:
    try: return _valid_payload_inner(action,payload)
    except (KeyError,TypeError,ValueError,OverflowError): return False


def ev_start_options(now: float, zone) -> tuple[list[dict[str,str]], str]:
    """Return valid 15-minute EV starts with the minimum three-minute lead."""
    now=float(now)
    first=ceil((now+180.0)/900.0)*900
    latest=int((now+24*3600)//900)*900
    current=datetime.fromtimestamp(now,zone)
    options=[]
    for stamp_value in range(first,latest+1,900):
        moment=datetime.fromtimestamp(stamp_value,zone)
        day="Today" if moment.date()==current.date() else "Tomorrow"
        options.append({"value":moment.isoformat(),"label":f"{day} {moment:%H:%M}"})
    return options,options[0]["value"] if options else ""


def dashboard_html(csrf: str) -> bytes:
    # Token is URL-safe random text supplied by the app process.
    token = json.dumps(csrf)
    page = r'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="color-scheme" content="dark light"><title>TYN Power Controller 1.1.2</title>
<style>
:root{--accent:#e68432;--bg:#111820;--panel:#1a242d;--line:#34414c;--text:#eef3f6;--muted:#aab7c0;--ok:#6ed3aa;--warn:#f0bb64;--bad:#ed8175}*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:15px/1.45 system-ui,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}header{position:sticky;top:0;z-index:3;background:#111820ed;border-bottom:1px solid var(--line);padding:12px max(16px,calc((100% - 1240px)/2));backdrop-filter:blur(10px)}.brand{display:flex;gap:12px;align-items:center}.mark{width:12px;height:28px;border-radius:6px;background:var(--accent)}h1{font-size:19px;margin:0}small,.muted{color:var(--muted)}nav{display:flex;gap:7px;overflow:auto;padding:11px 0 1px}nav a{min-height:40px;display:flex;align-items:center}.panel{display:none}.panel.active{display:block}.stale-banner{border:1px solid var(--warn);margin:0 0 12px}.hero-grid .hero-observation,.hero-grid .hero-advice{min-height:138px}.measured-grid .value{font-size:24px}.chart{touch-action:pan-x pan-y}nav a{color:var(--muted);text-decoration:none;padding:7px 10px;border:1px solid transparent;border-radius:9px;white-space:nowrap}nav a:hover,nav a.active{color:var(--text);border-color:var(--line);background:var(--panel)}main{max-width:1240px;margin:auto;padding:16px}section{scroll-margin-top:120px;margin:0 0 22px}.section-title{display:flex;align-items:end;justify-content:space-between;margin:0 0 10px}h2{font-size:17px;margin:0}.grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px}.card{background:var(--panel);border:1px solid var(--line);border-radius:13px;padding:13px;min-width:0}.card.wide{grid-column:span 2}.card.full{grid-column:1/-1}.label{font-size:12px;color:var(--muted);margin-bottom:5px}.value{font-size:19px;font-weight:700;overflow-wrap:anywhere}.detail{font-size:12px;color:var(--muted);margin-top:4px}.status{display:inline-flex;align-items:center;gap:6px}.dot{width:8px;height:8px;border-radius:50%;background:var(--muted)}.dot.ok{background:var(--ok)}.dot.warn{background:var(--warn)}.dot.bad{background:var(--bad)}button,select,input{font:inherit;color:inherit;background:#202c36;border:1px solid #465561;border-radius:8px;padding:8px 10px;max-width:100%}button{cursor:pointer}button.primary{background:var(--accent);border-color:var(--accent);color:#19130e;font-weight:700}button:disabled{opacity:.38;cursor:not-allowed;filter:saturate(.25)}.actions{display:flex;flex-wrap:wrap;gap:8px;margin-top:10px}.row{display:flex;align-items:center;justify-content:space-between;gap:10px;border-top:1px solid var(--line);padding:9px 0}.row:first-child{border:0;padding-top:0}.row:last-child{padding-bottom:0}.row .label{margin:0}.help{border-left:3px solid var(--accent);padding:8px 10px;background:#222b33;color:var(--muted);border-radius:0 8px 8px 0}.chart{width:100%;height:auto;display:block}.chart-legend{display:flex;gap:14px;flex-wrap:wrap;font-size:12px;color:var(--muted)}.swatch{display:inline-block;width:9px;height:9px;border-radius:2px;margin-right:5px}.formgrid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px}.formgrid label{display:grid;gap:4px;font-size:12px;color:var(--muted)}.radio-set{border:1px solid var(--line);border-radius:9px;padding:8px;display:flex;gap:12px;flex-wrap:wrap}.radio-set label{display:flex;align-items:center;gap:6px}.radio-set input{width:auto}.toast{position:fixed;bottom:16px;left:50%;transform:translateX(-50%);background:#27343e;border:1px solid #53636d;border-radius:10px;padding:10px 14px;z-index:5;display:none}.subnav{font-size:12px;color:var(--muted)}@media(max-width:800px){.grid{grid-template-columns:repeat(2,minmax(0,1fr))}.card.wide{grid-column:span 2}}@media(max-width:640px){body{padding-bottom:70px}header{position:sticky}nav{position:fixed;bottom:0;left:0;right:0;z-index:4;background:#111820f2;border-top:1px solid var(--line);border-bottom:0;padding:6px 8px calc(6px + env(safe-area-inset-bottom));justify-content:space-around;backdrop-filter:blur(10px)}nav a{flex:1;justify-content:center;padding:7px 4px;font-size:12px;min-height:44px}.hero-grid .hero-observation,.hero-grid .hero-advice{grid-column:span 2}.measured-grid{grid-template-columns:repeat(2,minmax(0,1fr))}.measured-grid .card.full{grid-column:span 2}main{padding:12px}.grid{grid-template-columns:minmax(0,1fr);gap:8px}.measured-grid{grid-template-columns:repeat(2,minmax(0,1fr))}.card,.card.wide,.card.full{grid-column:1;padding:11px}.measured-grid > .card:not(.full){grid-column:auto}.measured-grid .card.full{grid-column:span 2}.formgrid{grid-template-columns:minmax(0,1fr)}.section-title{align-items:flex-start;gap:6px;flex-direction:column}header{padding:10px 12px}.chart{height:auto}}
[hidden]{display:none!important}
:root{color-scheme:dark}
body{font-variant-numeric:tabular-nums}
h2,h3{margin:0}h3{font-size:16px}
nav .active{box-shadow:inset 0 -2px 0 var(--accent)}
.brand>div:nth-child(2){flex:1}
#link-status{font-size:12px;color:var(--ok)}
#link-status.error,.warn{color:var(--warn)}
#subtitle,.detail,.subnav,.label,small,.row{overflow-wrap:anywhere}
.row>*{min-width:0}.row>span:last-child{text-align:right}
.card{padding:16px}.hero-grid,.measured-grid{margin-bottom:20px}
.card>.label:first-child,.eyebrow{font-weight:650;font-size:13px;color:#c8d2da}
#preview{color:var(--accent);font-size:24px}#market{font-size:20px}
input,select,button,summary{min-height:42px}
button:focus-visible,a:focus-visible,input:focus-visible,summary:focus-visible,select:focus-visible{outline:3px solid var(--accent);outline-offset:3px}
button:disabled{opacity:.53}.actions button[aria-pressed=true]{border-color:var(--ok);color:var(--ok);background:#1a312b}
label,.input-label{display:grid;gap:5px;min-width:0;font-size:13px;color:#c9d5dd}
input,select{font-size:16px;width:100%;min-width:0;color:var(--text)}
input[type=checkbox],input[type=radio]{min-height:20px;width:19px;height:19px;accent-color:var(--accent);flex:none}
label.inline,.radio-set label{display:flex;align-items:center;min-height:38px}
summary{display:list-item;cursor:pointer;padding-top:8px}
details.help{margin:12px 0 0;padding:3px 10px 5px}
.help{font-size:13px}.help+button,.help+.actions{margin-top:10px}
.explainer{padding:8px 0;border-bottom:1px solid var(--line)}
.explainer summary{font-weight:600;font-size:14px}.explainer summary .metric-value{float:right}.explainer summary .metric-label{float:none}
.explainer p{margin:4px 0 8px}
.edit-head{display:flex;align-items:center;justify-content:space-between;gap:10px;margin:0 0 10px}
.edit-head p{margin:2px 0;color:var(--muted);font-size:13px}
.edit-head button{white-space:nowrap}.intent{margin:10px 0}.notice{margin-bottom:12px;padding:10px;border:1px solid var(--accent);background:var(--panel);border-radius:9px;overflow-wrap:anywhere}
#stale-banner{margin:0 0 10px}
.pair,.formgrid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;margin-top:8px}
.radio-set,.fullfield{grid-column:1/-1}
.pair>*{align-self:end}
.field{display:grid;grid-template-columns:1fr auto;gap:10px;align-items:end;margin-top:10px}
fieldset{border:1px solid var(--line);border-radius:8px;margin:8px 0;padding:8px;min-width:0}legend{color:var(--muted)}
.days{display:flex;flex-wrap:wrap;gap:1px 8px}
#manual-controls button{flex:1 1 130px}
button[data-action=release]{border-color:var(--warn);color:var(--warn)}
#authority{display:flex;justify-content:space-between;gap:12px;align-items:center;flex-wrap:wrap}
#authority .actions{margin:0}
@media(max-width:640px){
header{backdrop-filter:none;background:var(--bg)}.brand{gap:7px}h1{font-size:16px}
nav{gap:1px;padding:5px 2px calc(5px + env(safe-area-inset-bottom))}nav a{font-size:12px;min-width:0}
.grid:not(.measured-grid){grid-template-columns:minmax(0,1fr)}.grid:not(.measured-grid)>.card{grid-column:1}
.card{padding:12px}.measured-grid .card:not(.full){grid-column:span 1}.measured-grid .value{font-size:18px}
.row{align-items:start;gap:6px}#market{font-size:17px}.edit-head{align-items:start}
#authority .actions button,.intent button{flex:1}
}
a{color:#ffb579}
#rotate{display:none}
@media(max-width:800px) and (orientation:portrait){
 #rotate{display:block}
 #plot{display:none}
}
@media(max-height:500px) and (orientation:landscape){header{position:static}nav{position:static}body{padding-bottom:0}}
@media(max-width:430px){.formgrid{grid-template-columns:minmax(0,1fr)}}
body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Arial,"Liberation Sans","DejaVu Sans",sans-serif}
.hero-grid>.card{min-height:0!important}.hero-grid .value{line-height:1.3}
.brand>.mark{margin-right:4px;flex:none}
#notice{position:fixed;bottom:12px;left:50%;width:min(94%,600px);transform:translateX(-50%);box-shadow:0 4px 26px #0008;z-index:6;max-height:26vh;overflow:auto;padding:10px 52px 10px 12px;font-size:14px}
#dismiss{position:absolute;right:1px;top:1px;border:0;background:transparent;width:42px}
main{padding-bottom:126px}
@media(max-width:640px){#notice{bottom:calc(48px + env(safe-area-inset-bottom))}.hero-grid .value{font-size:18px}.hero-grid #preview{font-size:21px}#market{font-size:16px}}
#plot{scroll-margin-top:140px}
#plot .chart-legend{gap:0;margin:6px 0}
.chart-title{font-size:13px;font-weight:700;margin:10px 0 2px}.chart-title span{font-size:11px;font-weight:400;color:var(--muted);margin-left:6px}
.chart-legend span{margin:3px 15px 3px 0}
.chart-legend .swatch{display:inline-block;width:16px;height:0;border-top:3px solid var(--swatch);margin:0 6px 3px 0;vertical-align:middle}.chart-legend .swatch.incomplete{height:10px;width:0;border:0;border-left:2px dashed var(--swatch);transform:rotate(45deg)}.chart-legend .swatch.outline{height:9px;width:14px;border:1.5px solid var(--swatch);border-radius:0}.chart-legend .swatch.dashed{border-top-style:dashed}.chart-legend .swatch.fill{height:9px;border:0;border-radius:2px;background:var(--swatch);opacity:.65}
.actions{gap:0}.actions>*{margin:3px 6px 3px 0}
#authority .actions{display:grid;grid-template-columns:1fr 1fr;gap:12px}
#authority .actions>*{margin:0}
.weekly-ev-row{display:grid;grid-template-columns:minmax(60px,.55fr) minmax(150px,1fr) minmax(130px,.8fr);gap:12px;align-items:end;padding:8px 0;border-bottom:1px solid var(--line)}
.weekly-ev-row label.inline{align-self:center}
@media(max-width:640px){.weekly-ev-row{grid-template-columns:1fr 1fr}.weekly-ev-row label.inline{grid-column:1/-1}}
@media(max-height:500px) and (orientation:landscape){#plot{scroll-margin-top:0}}

</style></head><body><header><div class="brand"><div class="mark"></div><div><h1>TYN Power Controller 1.1.2</h1><small id="subtitle">Loading app-owned state…</small><span id="link-status">Connecting</span></div></div><nav aria-label="App sections"><a href="#overview" data-panel="overview">At home</a><a href="#workspace" data-panel="workspace">Plan</a><a href="#plans" data-panel="plans">EV &amp; AC</a><a href="#reserve" data-panel="reserve">Controls</a><a href="#settings" data-panel="settings">Settings</a><a href="#health" data-panel="health">Diagnostics</a></nav></header><main>
<div class="notice" id="notice" hidden><span id="result" role="status"></span><button id="dismiss" aria-label="Dismiss message">×</button></div><div id="stale-banner" class="help stale-banner" role="alert" hidden></div>
<section id="overview" class="panel active"><div class="section-title"><h2>Right now</h2><span id="asof" class="subnav"></span></div><div class="grid hero-grid"><article class="card wide hero-advice"><div class="label" id="hero-label">Controller now</div><div id="preview" class="value">Waiting</div><div id="preview-detail" class="detail">No command is implied by a preview.</div></article><article class="card wide"><div class="label">Current confirmed Amber pair</div><div id="market" class="value">Unconfirmed</div><div id="market-detail" class="detail">No coherent current pair</div></article></div>
<div class="grid measured-grid"><article class="card"><div class="label">Solar</div><div id="solar-value" class="value">Unavailable</div><div id="solar-detail" class="detail"></div></article><article class="card"><div class="label">Home</div><div id="home-value" class="value">Unavailable</div><div id="home-detail" class="detail"></div></article><article class="card"><div class="label">Battery</div><div id="battery-value" class="value">Unavailable</div><div id="battery-detail" class="detail"></div></article><article class="card"><div class="label">Grid</div><div id="grid-value" class="value">Unavailable</div><div id="grid-detail" class="detail"></div></article></div><div class="section-title"><div id="plant" class="subnav"></div><a href="#reserve" data-jump="reserve">Open controls</a></div><div class="section-title"><h2>Planning workspace</h2><a href="#workspace" data-jump="workspace">Open charts and quantities</a></div></section>
<section id="workspace" class="panel" aria-labelledby="workspace-title"><div class="section-title"><h2 id="workspace-title">Plan</h2><span id="workspace-asof" class="subnav"></span></div><div class="section-title"><h2>Energy &amp; prices</h2><span class="subnav">actual history and covered forecast</span></div><article class="card full"><div id="rotate" class="help">Rotate to landscape to view the 30-hour chart</div><div id="plot"><div id="chart-unavailable" class="detail" hidden></div><div class="chart-title">1 · Signed power balance <span>kW · supply above zero / use below zero · SOC %</span></div><svg id="chart-balance" class="chart" viewBox="0 0 960 260" role="img" aria-label="Signed stacked power balance and state of charge"></svg><div class="chart-title">2 · Market and grid flow <span>grid power kW · price ¢/kWh</span></div><svg id="chart-market" class="chart" viewBox="0 0 960 240" role="img" aria-label="Buy and feed-in prices with signed grid power"></svg><div id="flow-status" class="detail">Measured grid flow · current planned dispatch · forecast physical grid flow (not scheduled trades).</div><div id="price-history-status" class="detail">Historical price coverage is not available until confirmed pairs are recorded.</div><div class="chart-legend"><span><i class="swatch incomplete" style="--swatch:#d7dce0"></i>Partial measured bin · missing stream</span><span><i class="swatch fill" style="--swatch:#e68432"></i>Solar supply</span><span><i class="swatch fill" style="--swatch:#f07f78"></i>ESS discharge</span><span><i class="swatch fill" style="--swatch:#b699e9"></i>Grid import</span><span><i class="swatch" style="--swatch:#9e7dcb"></i>Measured zero grid flow · line</span><span><i class="swatch fill" style="--swatch:#47b99a"></i>House load</span><span><i class="swatch fill" style="--swatch:#f07f78"></i>ESS charge</span><span><i class="swatch fill" style="--swatch:#d9ca55"></i>Grid export</span><span><i class="swatch fill" style="--swatch:#c5a4ec"></i>Forecast SOC · shaded %</span><span><i class="swatch" style="--swatch:#c5a4ec"></i>Measured SOC · solid line</span><span><i class="swatch dashed" style="--swatch:#f2c35f"></i>Reserve / glide · dashed %</span><span><i class="swatch" style="--swatch:#b699e9"></i>Buy price · solid actual / dashed forecast</span><span><i class="swatch" style="--swatch:#d9ca55"></i>FiT · solid actual / dashed forecast</span><span><i class="swatch outline" style="--swatch:#fff"></i>Current planned dispatch outline</span><span><i class="swatch dashed" style="--swatch:#fff"></i>NOW</span></div><div class="help">Chart 1 stacks measured and forecast supply above zero and use below zero; solid history and translucent forecast bars preserve the distinction. A slash marks an incomplete measured bin. A true zero remains visible; unavailable intervals remain gaps. Price · ¢/kWh below $1, dollars otherwise.</div></div></div></article>
<div class="section-title"><h2>Why this recommendation?</h2><span class="subnav">Physical quantities are not sale instructions</span></div><div class="grid"><article class="card wide"><div class="label">Vo quantities</div><div id="quantities"></div></article><article class="card wide"><div class="label">Current Va decision</div><div id="value-plan"></div></article><article class="card full"><div class="label">Decision and execution</div><div id="decision" class="value">Unavailable</div><div id="decision-detail" class="detail">No verified device state is implied by this record.</div></article></div></section>
<section id="plans" class="panel" aria-labelledby="plans-title">
<div class="edit-head"><div><h2 id="plans-title">EV &amp; AC</h2><p>Forecast only. These controls do not start a charger or air conditioner.</p><p id="plans-asof"></p></div><button data-refresh>Refresh</button></div>
<div class="grid">
<article class="card wide"><h3>EV session and plan</h3><div class="value" id="ev-session">—</div><div id="ev-detail" class="detail"></div>
<div id="ev-plan-form" class="formgrid"></div><div id="ev-plan-methods" class="detail"></div><p id="ev-draft" class="help"></p>
<div class="actions"><button data-action="ev_plan_stage" class="app-action">Stage EV plan</button><button data-action="ev_plan_commit" class="app-action primary">Commit forecast</button><button data-action="ev_plan_cancel" class="app-action">Cancel forecast</button></div>
 </article>
<article class="card wide"><h3>Recurring EV forecast</h3><p class="detail">Optional · forecast only · no charger command. A committed one-off forecast takes precedence when it overlaps; metered sessions remain separate.</p><div id="ev-weekly-schedule"><p class="detail">Weekly EV forecast settings are unavailable.</p></div><div class="actions"><button data-action="settings_apply" class="app-action primary">Apply staged settings</button><button data-action="settings_restore" class="app-action">Discard staged settings</button><a href="#settings" data-jump="settings">Other configuration settings</a></div></article>
<article class="card wide"><h3>AC forecast</h3><div id="ac-status" class="value"></div><div class="detail" id="ac-detail"></div><div id="ac-controls"></div>
<p id="ac-cutoff-expl" class="detail"></p></article>
<article class="card full"><div id="plan-settings-note"></div><div class="actions"><a href="#settings" data-jump="settings">Open configuration settings</a></div></article>
</div></section>
<section id="reserve" class="panel" aria-labelledby="reserve-title">
<div class="edit-head"><div><h2 id="reserve-title">Controls</h2><p id="reserve-asof"></p></div><button data-refresh>Refresh</button></div>
<div class="grid">
<article class="card full" id="authority"><div><h3 id="control-status">Controller</h3><div id="control-readback" class="detail"></div><div id="control-reason" class="detail"></div></div>
<div class="actions"><button data-action="release" class="app-action">Release &amp; disarm</button><button data-action="arm" class="app-action primary">Arm controller</button></div></article>
<article class="card full"><h3>Manual dispatch</h3><div class="value" id="manual"></div><div id="manual-detail" class="detail"></div><div id="manual-controls" class="actions"></div><p class="detail">Standby, charge and export last 10 minutes. Self-consume stays selected until changed. Automatic restores controller decisions. Physical safety and authority rules still apply; manual profiles do not require confirmed economic prices.</p></article>
<article class="card full"><h3>Active settings readback</h3><div id="active-settings"></div><div class="actions"><a href="#settings" data-jump="settings">Edit settings</a></div></article>
</div></section>
<section id="settings" class="panel" aria-labelledby="settings-title"><div class="edit-head"><div><h2 id="settings-title">Settings</h2><p>Stage each change, then apply the validated draft.</p><p id="settings-asof"></p></div><button data-refresh>Refresh</button></div><div class="grid">
<article class="card wide"><h3>Backup reserve</h3><div class="detail">Three scheduled reserve blocks</div><div id="glide" class="value"></div><div class="actions"><label class="inline"><input type="checkbox" id="glide-enable">Use reserve glide</label><button data-action="backup_glide" class="app-action">Stage glide</button></div><div id="reserve-settings-fields"></div><div class="field"><div id="cutoff-input"></div><button data-action="sell_cutoff" class="app-action">Stage cutoff</button></div></article>
<article class="card wide"><h3>Price thresholds</h3><p class="detail">Enter AUD per kWh; the UI steps in $0.01. Curtailment blocks ordinary export below the entered feed-in tariff. Default: $0.01/kWh.</p><div id="threshold-settings"></div></article>
<article class="card wide"><h3>Solar forecast</h3><label class="inline"><input type="checkbox" id="shade">Shading correction</label><p class="detail">Accounts for predictable site shading and solar-position losses in the generation forecast.</p><label class="inline"><input type="checkbox" id="adaptive">Adaptive correction</label><p class="detail">When recent qualified PV readings show the remaining forecast is optimistic, reduces it. If readings are not qualified, no adaptive correction is applied.</p><button data-action="pv_model" class="app-action">Stage forecast options</button></article>
<article class="card wide"><h3>EV settings · calibration</h3><div id="ev-settings-fields"></div></article>
<article class="card wide"><h3>AC settings · forecast input</h3><p class="detail">The forecast assumes the AC switches off at 07:30 each morning. Enter your usual morning switch-off time, whether automatic or manual (for example, when you wake up). Leave blank to use 07:30. This affects the forecast only; it does not control the AC.</p><div id="ac-settings-fields"></div></article>
<article class="card full"><h3>Review and apply</h3><div id="settings-content"></div><div class="actions"><button data-action="settings_apply" class="app-action primary">Apply validated draft</button><button data-action="settings_restore" class="app-action">Discard staged changes</button></div><p class="detail">Applying settings does not change controller ARM or a committed EV forecast.</p></article>
</div></section>
<section id="health" class="panel"><div class="section-title"><h2>Diagnostics</h2><span class="subnav">Source quality, forecast readiness, timing and execution evidence</span></div><div class="grid"><article class="card"><div class="label">Plant input status</div><div id="health-status" class="value">—</div><div id="health-detail" class="detail">—</div></article><article class="card"><div class="label">Forecast readiness</div><div id="forecast-status" class="value">—</div><div id="forecast-detail" class="detail">—</div></article><article class="card"><div class="label">Input freshness</div><div id="freshness" class="value">—</div><div id="freshness-detail" class="detail">—</div></article><article class="card"><div class="label">Forecast options · draft</div><div id="pv-model" class="value">—</div><div id="pv-detail" class="detail">—</div></article><article class="card"><div class="label">Device readback</div><div id="readback" class="value">—</div><div id="readback-detail" class="detail">—</div></article><article class="card"><div class="label">Controller authority</div><div id="controller" class="value"></div><div class="detail" id="authority-note"></div><div id="dispatch" class="detail"></div><div id="release" class="value">—</div><a href="#reserve" data-jump="reserve">Open controls</a></article><article class="card full"><div class="label">Timing</div><div class="detail" id="browser-rendered"></div><div id="timing-detail" class="detail">No timing trace published.</div></article><article class="card full"><div class="label">Diagnostics</div><div id="diagnostics"></div></article></div></section>
</main><script>
const CSRF=__TOKEN__;const esc=x=>String(x??'—').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));const txt=(id,x)=>document.getElementById(id).textContent=displayText(x);
function row(label,value,detail=''){return `<div class="row"><span class="label">${esc(label)}</span><span><b>${esc(displayText(value))}</b>${detail?`<div class="detail">${esc(displayText(detail))}</div>`:''}</span></div>`}
function button(label,action,payload={},enabled=true,primary=false){return `<button class="app-action ${primary?'primary':''}" data-action="${esc(action)}" data-payload='${esc(JSON.stringify(payload))}' ${enabled?'':'disabled title="Not available from this app state"'}>${esc(label)}</button>`}
function chart(history,slots,now,reserveSchedule=[],currentSoc=null,currentReserve=null){
const one=document.getElementById('chart-balance'),two=document.getElementById('chart-market');
if(!one||!two)return;
const narrow=window.matchMedia('(max-width:640px)').matches,lo=now-6*3600,hi=now+24*3600;
const actual=history&&typeof history==='object'?history:{},pv=Array.isArray(actual.pv)?actual.pv:[],load=Array.isArray(actual.load)?actual.load:[],ess=Array.isArray(actual.ess)?actual.ess:[],grid=Array.isArray(actual.grid)?actual.grid:[],soc=Array.isArray(actual.soc)?actual.soc:[],actualPrices=Array.isArray(actual.prices)?actual.prices:[],future=Array.isArray(slots)?slots:[];
const dims=svg=>{const W=Math.max(460,Math.round(svg.clientWidth)||960),H=svg===one?260:240,L=48,R=svg===one?48:74,T=26,B=narrow?48:40;svg.setAttribute('viewBox',`0 0 ${W} ${H}`);svg.setAttribute('preserveAspectRatio','none');svg.style.aspectRatio=`${W} / ${H}`;return {W,H,L,R,T,B,x:t=>L+(Number(t)-lo)/(hi-lo)*(W-L-R),yp:v=>H-B-(Number(v)+14)/28*(H-T-B),ys:v=>H-B-Number(v)/100*(H-T-B)}};
const A=dims(one),B=dims(two),tickLabel=t=>new Intl.DateTimeFormat('en-AU',{timeZone:'Australia/Sydney',hour:'2-digit',minute:'2-digit',hourCycle:'h23'}).format(new Date(t*1000));
function axis(d,power=true,price=false,socAxis=false){let out='';for(let kw=-14;kw<=14;kw+=7){const y=d.yp(kw);out+=`<path d="M${d.L} ${y}H${d.W-d.R}" stroke="${kw===0?'#52616b':'#34414c'}" stroke-width="${kw===0?0.7:1}"/><text x="${d.L-7}" y="${y+4}" text-anchor="end" fill="#aab7c0" font-size="10">${kw}</text>`}for(let j=0;j<=6;j++){const t=lo+j*5*3600,x=d.x(t);out+=`<path d="M${x} ${d.H-d.B}v4" stroke="#53616d"/><text x="${x}" y="${d.H-9}" text-anchor="middle" fill="#aab7c0" font-size="10">${esc(tickLabel(t))}</text>`}if(socAxis)for(let v=0;v<=100;v+=25){const y=d.ys(v);out+=`<text x="${d.W-d.R+5}" y="${y+4}" fill="#c5a4ec" font-size="9">${v}%</text>`}if(price)for(let j=0;j<=4;j++){const v=d.pmin+(d.pmax-d.pmin)*j/4,y=d.yc(v),n=v*100,label=Math.abs(v)<1?`${n.toFixed(Math.abs(n)<10?1:0)}¢`:`$${v.toFixed(2)}`;out+=`<text x="${d.W-d.R+5}" y="${y+4}" fill="#aab7c0" font-size="9">${label}</text>`}return out}
function measuredPath(points,key,d,scale,sign=1,color='#fff',dash=''){let path='',open=false,last=null;for(const x of points){const t=Number(x.at_epoch),v=x[key];if(!Number.isFinite(t)||!Number.isFinite(v)){open=false;continue}if(last!==null&&(t-last>1200||t<last)){open=false}path+=`${open?'L':'M'}${d.x(t).toFixed(1)} ${scale(Number(v)*sign).toFixed(1)} `;open=true;last=t}return path?`<path d="${path}" fill="none" stroke="${color}" stroke-width="1.8" ${dash?`stroke-dasharray="${dash}"`:''}/>`:''}
function pricePath(rows,key,d,color,dash=''){let out='',lastEnd=null,lastValue=null;for(const row of rows){const a=Number(row.start_epoch),b=Number(row.end_epoch),v=row[key];if(!Number.isFinite(a)||!Number.isFinite(b)||b<=a||!Number.isFinite(v)){lastEnd=null;lastValue=null;continue}const x1=d.x(a),x2=d.x(b),y=d.yc(v),cont=lastEnd!==null&&Math.abs(a-lastEnd)<.01;out+=`<path d="${cont?`M${x1} ${d.yc(lastValue)}V${y}H${x2}`:`M${x1} ${y}H${x2}`}" fill="none" stroke="${color}" stroke-width="2" ${dash?`stroke-dasharray="${dash}"`:''}/>`;lastEnd=b;lastValue=v}return out}
function bar(x1,x2,yTop,yBottom,color,opacity=.84){const width=Math.max(.5,x2-x1);return `<rect x="${x1}" y="${Math.min(yTop,yBottom)}" width="${width}" height="${Math.max(1.2,Math.abs(yBottom-yTop))}" fill="${color}" fill-opacity="${opacity}"/>`}
function powerStack(row,d,opacity=.84){const a=Number(row.start_epoch),b=Number(row.end_epoch),x1=d.x(a),x2=d.x(b);if(!Number.isFinite(a)||!Number.isFinite(b)||b<=a)return '';let out='',pos=0,neg=0;for(const [key,color] of [['pv_kw','#e68432'],['ess_kw','#f07f78'],['grid_kw','#b699e9']]){const n=row[key];if(!Number.isFinite(n)||n<=0)continue;out+=bar(x1,x2,d.yp(pos+n),d.yp(pos),color,opacity);pos+=n}for(const [key,color] of [['load_kw','#47b99a'],['ess_kw','#f07f78'],['grid_kw','#d9ca55']]){const raw=row[key];if(!Number.isFinite(raw))continue;const n=key==='load_kw'?-Math.abs(raw):raw;if(n>=0)continue;out+=bar(x1,x2,d.yp(neg),d.yp(neg+n),color,opacity);neg+=n}return out}
const balanceW=Math.max(460,Math.round(one.clientWidth)||960),balanceH=260,balanceL=48,balanceR=48,balanceT=26,balanceB=narrow?48:40;
const d1={...A};let bars='';for(const row of future)bars+=powerStack(row,d1,.45);
const aligned=new Map();for(const [rows,key] of [[pv,'pv_kw'],[load,'load_kw'],[ess,'ess_kw'],[grid,'grid_kw']])for(const sample of rows){const at=Number(sample.at_epoch),value=sample[key];if(!Number.isFinite(at)||!Number.isFinite(value))continue;const bucket=Math.round(at/60)*60;if(!aligned.has(bucket))aligned.set(bucket,{start_epoch:bucket-30,end_epoch:bucket+30});aligned.get(bucket)[key]=value}
let measuredBars='',incompleteMarks='';for(const sample of aligned.values()){const complete=['pv_kw','load_kw','ess_kw','grid_kw'].every(key=>Number.isFinite(sample[key]));measuredBars+=powerStack(sample,d1,complete ? .92 : .56);if(!complete){const x=d1.x((Number(sample.start_epoch)+Number(sample.end_epoch))/2);incompleteMarks+=`<path data-balance-incomplete="true" d="M${x-3} ${d1.T+8}l6 -6" stroke="#d7dce0" stroke-width="1.6" stroke-dasharray="2 1"/>`}}
let reserveLine='';if((Array.isArray(reserveSchedule)&&reserveSchedule.length)||Number.isFinite(currentReserve)){const valid=(Array.isArray(reserveSchedule)?reserveSchedule:[]).filter(x=>Number.isFinite(x.at_epoch)&&Number.isFinite(x.reserve_percent)).sort((a,b)=>a.at_epoch-b.at_epoch),prior=valid.filter(x=>x.at_epoch<=now).at(-1),current=Number.isFinite(currentReserve)?currentReserve:prior?.reserve_percent,points=[...(Number.isFinite(current)?[{at_epoch:now,reserve_percent:current}]:[]),...valid.filter(x=>x.at_epoch>now)];let path='';for(let i=0;i<points.length;i++){const q=points[i],x=d1.x(q.at_epoch),y=d1.ys(q.reserve_percent);path+=i?`H${x}V${y}`:`M${x} ${y}`;if(i+1<points.length)path+=`H${d1.x(points[i+1].at_epoch)}`}if(path)reserveLine=`<path d="${path}" fill="none" stroke="#f2c35f" stroke-width="1.8" stroke-dasharray="6 3"/>`}
const anchorSoc=Number.isFinite(currentSoc)?currentSoc:null;const socPoints=[...(Number.isFinite(anchorSoc)?[{at_epoch:now,soc_percent:anchorSoc,src:'Measured now'}]:[]),...future.filter(x=>Number.isFinite(x.soc_percent)&&Number.isFinite(x.start_epoch)&&x.start_epoch>now).map(x=>({at_epoch:x.start_epoch,soc_percent:x.soc_percent,src:'Vo physical baseline'}))].filter(x=>Number.isFinite(x.at_epoch)&&Number.isFinite(x.soc_percent));let socPath='',lastSoc=null,socOpen=false;for(const q of socPoints){if(lastSoc!==null&&q.at_epoch-lastSoc>1800){if(socOpen)socPath+=`L${d1.x(lastSoc).toFixed(1)} ${d1.ys(0).toFixed(1)}Z `;socOpen=false}if(!socOpen){socPath+=`M${d1.x(q.at_epoch).toFixed(1)} ${d1.ys(0).toFixed(1)}L${d1.x(q.at_epoch).toFixed(1)} ${d1.ys(q.soc_percent).toFixed(1)} `;firstSoc=q.at_epoch}else socPath+=`L${d1.x(q.at_epoch).toFixed(1)} ${d1.ys(q.soc_percent).toFixed(1)} `;socOpen=true;lastSoc=q.at_epoch}if(socOpen)socPath+=`L${d1.x(lastSoc).toFixed(1)} ${d1.ys(0).toFixed(1)}Z`;const socSvg=socPath?`<path d="${socPath}" fill="#c5a4ec" fill-opacity=".16" stroke="none"/>`:'';
const actualLines='';const socActualLine=measuredPath(soc,'soc_percent',d1,d1.ys,1,'#c5a4ec');
const nowLine=(d)=>`<path d="M${d.x(now)} ${d.T}V${d.H-d.B}" stroke="#fff" stroke-width="1.2" stroke-dasharray="4 3"/><text x="${d.x(now)+4}" y="${d.T+10}" fill="#fff" font-size="9">NOW</text>`;
one.innerHTML=`${axis(d1,true,false,true)}<defs><clipPath id="balance-clip"><rect x="${d1.L}" y="${d1.T}" width="${d1.W-d1.L-d1.R}" height="${d1.H-d1.T-d1.B}"/></clipPath></defs><g clip-path="url(#balance-clip)">${measuredBars}${bars}${incompleteMarks}${actualLines}${socActualLine}${socSvg}${reserveLine}${nowLine(d1)}</g><text x="${d1.L}" y="15" fill="#aab7c0" font-size="10">Power · kW · fixed ±14</text><text x="${d1.W-d1.R+3}" y="15" fill="#c5a4ec" font-size="9">SOC · %</text>`;
const priceValues=[...actualPrices.flatMap(x=>[x.import_aud_kwh,x.export_aud_kwh]),...future.flatMap(x=>[x.import_aud_kwh,x.export_aud_kwh])].filter(Number.isFinite);let pmin=Math.min(0,...priceValues),pmax=Math.max(.01,...priceValues);if(pmax-pmin<.01)pmax=pmin+.01;const d2={...B,pmin,pmax,yc:v=>B.H-B.B-(Number(v)-pmin)/(pmax-pmin)*(B.H-B.T-B.B)};let gridBars='';const gridRows=grid.filter(x=>Number.isFinite(x.at_epoch)&&Number.isFinite(x.grid_kw));for(const q of gridRows){const a=q.at_epoch-30,b=q.at_epoch+30,x1=d2.x(a),x2=d2.x(b),z=d2.yp(0),y=d2.yp(q.grid_kw),color=q.grid_kw>0?'#b699e9':q.grid_kw<0?'#d9ca55':'#9e7dcb';if(q.grid_kw===0)gridBars+=`<path d="M${x1} ${z}H${x2}" stroke="${color}" stroke-width="2.2"/>`;else gridBars+=bar(x1,x2,y,z,color,.58)}for(const row of future){if(!Number.isFinite(row.grid_kw))continue;const a=Number(row.start_epoch),b=Number(row.end_epoch),z=d2.yp(0),y=d2.yp(row.grid_kw);gridBars+=bar(d2.x(a),d2.x(b),y,z,row.grid_kw>=0?'#b699e9':'#d9ca55',.34)}
for(const row of future){if(!Number.isFinite(row.va_grid_kw))continue;const a=Number(row.start_epoch),b=Number(row.end_epoch),z=d2.yp(0),y=d2.yp(row.va_grid_kw),x1=d2.x(a),x2=d2.x(b);if(row.va_grid_kw===0)gridBars+=`<path d="M${x1} ${z-2}H${x2}" stroke="#fff" stroke-width="2.5"/>`;else gridBars+=`<rect x="${x1}" y="${Math.min(z,y)-1}" width="${Math.max(.5,x2-x1)}" height="${Math.max(3,Math.abs(z-y)+2)}" fill="none" stroke="#fff" stroke-width="1.5"/>`}
const prices=pricePath(actualPrices,'import_aud_kwh',d2,'#b699e9')+pricePath(actualPrices,'export_aud_kwh',d2,'#d9ca55')+pricePath(future,'import_aud_kwh',d2,'#b699e9','5 3')+pricePath(future,'export_aud_kwh',d2,'#d9ca55','5 3');
two.innerHTML=`${axis(d2,true,true,false)}<defs><clipPath id="market-clip"><rect x="${d2.L}" y="${d2.T}" width="${d2.W-d2.L-d2.R}" height="${d2.H-d2.T-d2.B}"/></clipPath></defs><g clip-path="url(#market-clip)">${gridBars}${prices}${nowLine(d2)}</g><text x="${d2.L}" y="15" fill="#aab7c0" font-size="10">Signed grid power · kW · import + / export −</text><text x="${d2.W-d2.R+3}" y="15" fill="#aab7c0" font-size="9">Price · ¢/kWh</text>`;
const chartState={history:actual,slots:future,lo,hi,d1,d2};
}
function fmtPrice(v){if(v==null||v===""||typeof v==="boolean")return "Unavailable";if(!Number.isFinite(Number(v)))return 'Unavailable';const n=Number(v);if(Math.abs(n)<1){let c=Number((n*100).toFixed(1));if(Object.is(c,-0))c=0;return `${c.toFixed(1)}¢/kWh`}let d=Number(Math.abs(n).toFixed(2));if(Object.is(d,-0))d=0;return `${n<0?'-':''}$${d.toFixed(2)}/kWh`}
function sydneyTime(value){if(!Number.isFinite(epoch(value)))return '—';const d=typeof value==='number'?new Date(value*1000):new Date(value);return Number.isNaN(d.getTime())?'—':new Intl.DateTimeFormat('en-AU',{timeZone:'Australia/Sydney',dateStyle:'short',timeStyle:'medium'}).format(d)}
function localClock(value){if(!Number.isFinite(epoch(value)))return '—';const d=typeof value==='number'?new Date(value*1000):new Date(value);if(Number.isNaN(d.getTime()))return '—';const zone='Australia/Sydney',time=new Intl.DateTimeFormat('en-AU',{timeZone:zone,hour:'2-digit',minute:'2-digit',hourCycle:'h23'}).format(d),parts=x=>Object.fromEntries(new Intl.DateTimeFormat('en-CA',{timeZone:zone,year:'numeric',month:'2-digit',day:'2-digit'}).formatToParts(x).map(p=>[p.type,p.value])),target=parts(d),today=parts(new Date()),date=target.year===today.year&&target.month===today.month&&target.day===today.day?'':new Intl.DateTimeFormat('en-AU',{timeZone:zone,weekday:'short',day:'numeric',month:'short'}).format(d)+' · ';return date+time}
function friendlyAction(value){const labels={SELF_CONSUME:'Self-consume',SAFE_FALLBACK:'Safe fallback',BUY:'Buy from grid',SELL:'Sell',RELEASE_PV:'Release solar export',RATION_ESS:'Reserve battery for load',REVIEW:'Review required'},text=String(value??'Unavailable').replace(/^Read-only preview(?: required)?:\s*/i,'').trim(),match=text.match(/(?:Intent\.)?(SELF_CONSUME|SAFE_FALLBACK|BUY|SELL|RELEASE_PV|RATION_ESS|REVIEW)/i);return match?labels[match[1].toUpperCase()]:text.replace(/_/g,' ')}
function durationLabel(a,b){const minutes=(Date.parse(b)-Date.parse(a))/60000;if(!Number.isFinite(minutes)||minutes<0)return 'duration unavailable';return minutes>=60?`${(minutes/60).toFixed(1)} h`:`${Math.round(minutes)} min`}
function elapsedMs(a,b){const x=Date.parse(a),y=Date.parse(b);return Number.isFinite(x)&&Number.isFinite(y)?Math.max(0,Math.round(y-x))+' ms':'—'}
function renderStatus(s){const quantityOpen=all('#quantities details').map(x=>x.open);document.getElementById('stale-banner').hidden=true;document.getElementById('chart-unavailable').hidden=true;txt('subtitle',`${s.mode==='observe-only'?'Observe only':(s.controller?.arm_requested===true?(s.controller?.state==='Armed'?'ARM · Executor active':'ARM · SAFE'):(s.controller?.state||'Unknown'))}`);txt('asof',`Updated ${time(s.as_of)}`);txt('workspace-asof',`Updated ${time(s.as_of)}`);txt('controller',s.controller?.arm_requested===true?(s.controller?.state==='Armed'?'ARM · Executor active':'ARM · SAFE'):(s.controller?.state||'Unavailable'));txt('dispatch',human(s.controller?.reason));txt('authority-note',s.controller?.authority_note||'Device state is not inferred from controller status.');txt('plant',s.plant?.state||'Unavailable');const e=s.energy||{},b=s.battery||{},g=s.grid||{};txt('solar-value',e.pv_kw==null?'Unavailable':`${Number(e.pv_kw).toFixed(1)} kW`);txt('solar-detail',e.pv_status==='fresh'?'Current measured value':e.pv_status==='stale'?'Last measured value · stale':(e.pv_status||'Quality unavailable'));txt('home-value',e.load_kw==null?'Unavailable':`${Number(e.load_kw).toFixed(1)} kW`);txt('home-detail',e.load_status==='fresh'?'Current measured value':e.load_status==='stale'?'Last measured value · stale':(e.load_status||'Quality unavailable'));txt('battery-value',b.soc_percent==null?'SOC unavailable':`${Number(b.soc_percent).toFixed(0)}% SOC`);txt('battery-detail',Number.isFinite(b.soc_percent)&&Number.isFinite(b.capacity_kwh)&&b.capacity_kwh>0?`${(Number(b.soc_percent)*Number(b.capacity_kwh)/100).toFixed(2)} kWh stored · ${b.reserve_percent==null?'Reserve unavailable':`reserve ${Number(b.reserve_percent).toFixed(0)}%`} · glide ${b.glide_state||'unknown'}`:(b.reserve_percent==null?'Stored energy unavailable · reserve unavailable':`Stored energy unavailable · reserve ${Number(b.reserve_percent).toFixed(0)}% · glide ${b.glide_state||'unknown'}`));const gp=Number.isFinite(g.power_kw)?g.power_kw:null;txt('grid-value',gp==null?(g.state||'Unavailable'):`${gp>0?'+':''}${gp.toFixed(3)} kW ${gp>0?'import':gp<0?'export':'flow'}`);txt('grid-detail',`${g.state||'Grid state unavailable'} · ${g.power_status||'power unavailable'}${Number.isFinite(g.power_age_seconds)?` · ${Math.round(g.power_age_seconds)} s old`:''}`);renderNow(s);
el('quantities').innerHTML=quantities(s.vo?.quantities||{})+(Object.keys(s.vo?.quantities||{}).length?'':'<div class="detail">Vo/Va quantities unavailable</div>');all('#quantities details').forEach((x,i)=>{x.open=quantityOpen[i]===true})
const va=s.va||{},assessment=s.va_assessment||{},market=s.market||{};const assessed=assessment.status==='evaluated'&&assessment.current===true;const neutral=assessed&&va.action==='self_consume'&&va.reason_code==='neutral_no_supported_economic_action';const quantity=assessed&&count(va.quantity_kwh)?`${Number(va.quantity_kwh).toFixed(2)} kWh`:assessed?'Quantity unavailable':'Not evaluated';const confirmedPrices=market.confirmed===true&&count(market.import_aud_kwh)&&count(market.export_aud_kwh)?`Buy ${fmtPrice(market.import_aud_kwh)} · Feed-in ${fmtPrice(market.export_aud_kwh)}`:'Unavailable · no current confirmed pair';
const noArm=s.controller?.arm_requested!==true,preview=s.read_only_preview||{},previewDecision=preview.vo_va?.decision||{},previewCurrent=noArm&&!pending(s)&&preview.status==='available'&&epoch(preview.valid_until_local||preview.valid_until)>epoch(s.as_of)
const visibleDecision=pending(s)?'SAFE pending · no economic intent is active':previewCurrent?human(previewDecision.intent||'No selection'):assessed?human(va.action):(assessment.label||'Not evaluated')
const visibleQuantity=pending(s)?'Not applicable':previewCurrent?(count(previewDecision.quantity_kwh)?Number(previewDecision.quantity_kwh).toFixed(2)+' kWh':'Quantity unavailable'):quantity
el('value-plan').innerHTML=[row(pending(s)?'Execution':previewCurrent?'Read-only advisory':assessed?'Current Va decision':'Va status',visibleDecision,previewCurrent?join(previewDecision.explanation||preview.reason,'No actuator profile is active'):''),row('Quantity',visibleQuantity,previewCurrent?'Preview only':assessed&&va.deadline?`Deadline ${localClock(va.deadline)}`:''),row('Current confirmed prices',confirmedPrices)].join('')
if(panel==='workspace')chart(s.history,s.timeline,Date.parse(s.as_of)/1000,s.reserve_schedule||[],s.battery?.soc_percent,s.battery?.reserve_percent);txt('flow-status','Measured grid flow · current planned dispatch · forecast physical grid flow (not scheduled trades).');const hist=s.history?.prices||[];txt('price-history-status',hist.length?'Measured confirmed price history; genuine coverage gaps are left empty.':'Historical price history unavailable · no confirmed pairs in this window.');
const model=s.forecast_model||{};
const adj=model.pv_adjustment||null;const adjustText=adj?`P50 ${adj.raw_p50_kw==null?'—':Number(adj.raw_p50_kw).toFixed(2)+' kW'} · shade factor ${adj.shade_factor==null?'—':Number(adj.shade_factor).toFixed(3)} · adaptive ${adj.adaptive_active?'active '+(Number(adj.adaptive_reduction)*100).toFixed(0)+'%':'not applied'} · ${adj.adaptive_qualification||'qualification unknown'} · effective ${adj.effective_pv_kw==null?'—':Number(adj.effective_pv_kw).toFixed(2)+' kW'}`:'';const ast=model.adaptive_state||{};const astText=`Geometry ${model.site_geometry||'unavailable'} · selected ${ast.selected_model||'model unavailable'} · issue ${time(ast.source_issue_at)} · state ${time(ast.state_at)} · generation ${time(ast.generated_at)} · last bin ${time(ast.last_accepted_bin_at)} · correction ${ast.correction_percent==null?'—':Number(ast.correction_percent).toFixed(1)+'%'} · persistence ${ast.persistence_minutes==null?'—':ast.persistence_minutes+' min'} · reason ${ast.source_reason||ast.qualification||'—'}`;txt('pv-model',`Shading ${model.shading==null?'—':model.shading?'on':'off'} · adaptive ${model.adaptive==null?'—':model.adaptive?'on':'off'}`);txt('pv-detail',[model.detail,adjustText,astText].filter(Boolean).join(' · '));txt('health-status',s.health?.status||'Unavailable');txt('health-detail',s.health?.detail||'');txt('forecast-status',s.forecast_readiness?.status||'Unavailable');txt('forecast-detail',s.forecast_readiness?.detail||'');txt('freshness',s.health?.freshness||'Unavailable');txt('freshness-detail',s.health?.source_detail||'');txt('readback',s.dispatch?.readback||'Unavailable');txt('readback-detail',observed(s));txt('release',pending(s)?'SAFE pending':s.controller?.arm_requested===true?'ARM intent retained · executor '+(s.controller?.state==='Armed'?'active':'SAFE'):join(s.controller?.state,human(s.controller?.reason)));const tr=s.timing||{},pair=tr.confirmed_pair||{},vo=tr.vo_precompute||{},vaTiming=tr.va_resolve||{},adv=tr.advisory_published||{};txt('timing-detail',`Amber pair arrival ${sydneyTime(pair.last_leg_received_at)||'not observed'} · confirmed pair ${sydneyTime(pair.pair_observed_at)||'—'} · pair confirmation elapsed ${elapsedMs(pair.last_leg_received_at,pair.pair_observed_at)} · Vo ready ${sydneyTime(vo.completed_at)||'not recorded'}${vo.duration_ms==null?'':` · elapsed ${vo.duration_ms} ms (${vo.status})`} · Va execution ${sydneyTime(vaTiming.completed_at)||'not recorded'}${vaTiming.duration_ms==null?'':` · elapsed ${vaTiming.duration_ms} ms (${vaTiming.status})`} · ${s.mode==='observe-only'?`advisory published ${time(adv.published_at,'Not published')}${adv.duration_ms==null?'':` · elapsed ${adv.duration_ms} ms`}`:`executor verification ${sydneyTime(s.execution?.verified_at)||'not recorded'}`}. Browser rendering is separate from Va execution time.`);const alternatives=assessed?[row('Raw decision rationale',va.reason??'Unavailable · no rationale recorded'),row('Va hedge comparison',va.hedge_summary??(neutral?'Not applicable':'Unavailable · no comparison recorded')),row('Va wait comparison',va.waiting_comparison??(neutral?'Not applicable':'Unavailable · no comparison recorded'))].join(''):'';const chartAge=(s.chart_projection||'').match(/last completed (\d+) ago/);const projectionDetail=chartAge?(s.chart_projection||'').replace(/last completed \d+ ago/,`last completed ${Number(chartAge[1])<60?chartAge[1]+' s':Math.floor(Number(chartAge[1])/60)+' min'} ago`):(s.chart_projection||'Projection details unavailable');const priceCoverage=hist.length?`${hist.length} measured confirmed intervals; gaps remain empty.`:'No confirmed price intervals recorded in the chart window.';document.getElementById('diagnostics').innerHTML=alternatives+row('Chart projection',projectionDetail)+row('Price history coverage',priceCoverage)+(s.diagnostics||[]).map(x=>row(x.name,x.state,x.detail)).join('')||'<span class="muted">No diagnostics published.</span>';
}
const el=id=>document.getElementById(id), one=(q,host=document)=>host.querySelector(q), all=(q,host=document)=>Array.from(host.querySelectorAll(q))
const count=x=>Number.isFinite(x), join=(...xs)=>xs.filter(x=>typeof x==='string'&&x.trim()).join(' · ')
function epoch(v){
  if(v==null||v===''||typeof v==='boolean')return NaN
  const ms=typeof v==='number'?v*1000:Date.parse(v)
  return ms>0&&Number.isFinite(ms)?ms:NaN
}
const time=(v,empty='—')=>Number.isFinite(epoch(v))?sydneyTime(v):empty
// Human-readable diagnostic text may include ISO timestamps alongside words.
// Keep machine values unchanged; localize only at the rendered text boundary.
function displayText(value){return String(value??'—').replace(/\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})\b/g,x=>Number.isFinite(epoch(x))?sydneyTime(x):x)}

function period(value){
  if(typeof value!=='string'||!value)return ''
  const t=value.split(/ to | → /)
  return t.length===2&&t.every(x=>Number.isFinite(epoch(x)))?t.map(localClock).join(' – '):''
}
const names={auto:'Automatic',self:'Self-consume',standby:'Standby',charge_pv:'Charge PV',export_pv:'Export PV',sell:'Sell',buy:'Charge',VALUE_EXPORT:'Value export',SAFE_VERIFIED:'SAFE verified',SAFE_PENDING:'SAFE pending'}
function human(k){return names[k]||friendlyAction(k)}
function observed(s){
  if(s.mode==='observe-only')return 'Observe only · no device readback'
  const r=s.dispatch?.readback_snapshot,f=r?.fields
  if(!f?.mode)return 'Device readback unavailable'
  const at=typeof r.observed_at==='string'?time(r.observed_at):''
  if(s.execution?.stage==='safe_pending')return 'Final SAFE readback pending · cached fields are historical'
  return s.controller?.arm_requested!==true?join(s.execution?.stage==='safe_verified'?'Historical SAFE readback snapshot':'Historical cached device snapshot · no SAFE claim',human(f.mode),count(f.export)?'export limit '+f.export+' kW':'limit unknown',at,'Not a live readback'):
    join('Device readback · '+human(f.mode),count(f.export)?'export limit '+f.export+' kW':'limit unknown',at)
}
function pending(s){
  return s.dispatch?.safety_pending===true||s.controller?.safety_pending===true||/pending/i.test([s.dispatch?.release_state,s.controller?.reason].join(' '))
}
function showPair(s){
  const m=s.market||{},bounds=String(m.interval||'').split(' to ').map(epoch),n=epoch(s.as_of)
  const valid=m.confirmed===true&&count(m.import_aud_kwh)&&count(m.export_aud_kwh)&&bounds.length===2&&bounds[0]<=n&&n<bounds[1]
  txt('market',valid?'Buy '+fmtPrice(m.import_aud_kwh)+'  ·  Sell '+fmtPrice(m.export_aud_kwh):'Unconfirmed')
  txt('market-detail',valid?'Confirmed · '+period(m.interval):'Waiting for both current Amber prices')
}
function renderNow(s){
  showPair(s)
  const obs=s.mode!=='commissioning',ctrl=s.controller||{},rec=s.decision||{},assessment=s.va_assessment||{status:'unresolved',label:'No current Va evaluation'},snap=epoch(s.as_of)
  const current=assessment.status==='evaluated'&&assessment.current===true
  const pr=(obs||ctrl.arm_requested!==true)?(s.read_only_preview||{}):{},advEnd=pr.valid_until_local||pr.valid_until
  const forecast=pr.vo_va||{},activePreview=pr.status==='available'&&epoch(advEnd)>snap
  const manual=s.manual?.mode,reason=human(ctrl.reason||'Waiting for controller')
  let title,detail
  if(obs){
    title=activePreview?'Read-only preview · '+human(forecast.decision?.intent||'No selection'):current?'Va · '+(assessment.label||human(rec.action)):assessment.label||'No current Va evaluation'
    detail=activePreview?join(forecast.decision?.explanation||pr.reason,pr.valid_until_local?'Preview until '+localClock(pr.valid_until_local):'','Read only · no active actuator profile'):
      join(assessment.reason,assessment.evaluated_at?'Evaluated '+localClock(assessment.evaluated_at):null,'Read only · no command sent')
  }else if(pending(s)){
    title='SAFE release pending';detail=join('Final SAFE readback is unverified','No economic intent is active')
  }else if(ctrl.arm_requested!==true){
    const preview=s.read_only_preview||{},previewDecision=preview.vo_va?.decision||{},valid=preview.status==='available'&&epoch(preview.valid_until_local||preview.valid_until)>snap
    title=valid?'Read-only preview · '+human(previewDecision.intent||'No selection'):'Disarmed'
    detail=join(valid?(previewDecision.explanation||preview.reason):preview.reason,'Operator DISARM',s.execution?.stage==='safe_pending'?'Final SAFE readback pending':s.execution?.stage==='safe_verified'?'SAFE verified at last transition':'Device SAFE not confirmed','Advisory only · not an active actuator profile')
  }else{
    title=pending(s)?'SAFE pending':ctrl.arm_requested===true&&ctrl.state!=='Armed'?'ARM · SAFE':ctrl.arm_requested===true&&manual&&manual!=='auto'?'ARM · Selected · '+human(manual):ctrl.state==='Armed'?'ARM · '+(manual&&manual!=='auto'?'Selected · '+human(manual):reason):'Disarmed'
    detail=join('Operator '+(ctrl.arm_requested===true?'ARM':'DISARM'),reason,observed(s))
  }
  txt('hero-label',obs?'Current Va status · observe only':'Controller / executor status')
  txt('preview',title);txt('preview-detail',detail)
  const assessmentLabel=assessment.label||'No current Va evaluation'
  const disarmedPreview=ctrl.arm_requested!==true?(s.read_only_preview||{}):{},disarmedValid=ctrl.arm_requested!==true&&!pending(s)&&disarmedPreview.status==='available'&&epoch(disarmedPreview.valid_until_local||disarmedPreview.valid_until)>snap,previewIntent=disarmedPreview.vo_va?.decision?.intent
  txt('decision',disarmedValid?'Read-only preview · '+human(previewIntent||'No selection'):current?human(rec.action):assessmentLabel)
  const slotText=assessment.slot_start?`Slot ${localClock(assessment.slot_start)}${assessment.slot_end?' – '+localClock(assessment.slot_end):''}`:null
  const evaluatedText=assessment.evaluated_at?'Evaluated '+localClock(assessment.evaluated_at):null
  const previousText=assessment.previous?`Previous: ${human(assessment.previous.action)} at ${localClock(assessment.previous.evaluated_at||assessment.previous.slot_start)}`:null
  txt('decision-detail',pending(s)?'SAFE release pending · no economic intent is active':disarmedValid?join(disarmedPreview.vo_va?.decision?.explanation||disarmedPreview.reason,disarmedPreview.valid_until_local?'Preview until '+localClock(disarmedPreview.valid_until_local):'', 'Advisory only · no active actuator profile'):join(assessment.reason,slotText,evaluatedText,previousText,`Executor: ${s.execution?.label||'status unavailable'} · ${s.execution?.readback||'readback unavailable'}`))

}
function quantities(q){
 const items=[
 ['Q1','Grid needed','How much grid energy will we need to meet demand before solar returns?'],
 ['Q2','Battery above needs','How much stored energy is left after household demand and reserve until solar returns?'],
 ['Q3','Excess solar','How much solar power will go unused because the house and battery cannot absorb it?'],
 ['Q4','Battery available to sell','How much battery energy above needs can be sold while tomorrow’s timestamped load forecast is served and the battery recovers to the normal sell cutoff plus 5 percentage points after any planned EV charging? Unavailable means the covered forecast cannot establish that result; a displayed zero means it was resolved and none qualifies.']]
 return items.map(([k,label,question])=>{
   const item=q[k]||{},v=item.kwh,display=count(v)?v.toFixed(2)+' kWh':item.status==='not_applicable'?'Not applicable':'Unavailable'
   const q1Curve=k==='Q1'&&Array.isArray(item.obligations)?item.obligations.map(x=>count(x.cumulative_kwh)?x.cumulative_kwh.toFixed(2)+' kWh by '+localClock(x.due_at):'').filter(Boolean).join(' · '):''
   const timing=k==='Q1'?join(item.first_deficit?'First deficit '+localClock(item.first_deficit):'No firm shortfall',item.deadline?'Total bridge need through '+localClock(item.deadline):'No deadline published',q1Curve):join(item.status==='unavailable'?item.reason:'',item.deadline?'By '+localClock(item.deadline):'No deadline published')
   return '<details class="explainer"><summary title="'+esc(question)+'"><span class="metric-value">'+esc(display)+'</span><span class="metric-label">'+esc(label)+'</span></summary><p>'+esc(question)+'</p><small>'+esc(join(timing))+'</small></details>'
 }).join('')
}
function input(label,key,type,value,attr=''){
 return '<label>'+esc(label)+'<input type="'+type+'" '+key+' value="'+esc(value??'')+'" '+attr+' required></label>'
}
function num(x){
 if(!x||!x.value.trim()||!count(Number(x.value))||!x.checkValidity()){x?.reportValidity();throw Error('Enter a valid number in the indicated range.')}
 return Number(x.value)
}
function fields(list){
 const bounds={charger_a:'min="1" max="40"',ev_factor:'min="0.9" max="1"',kwh_per_soc:'min="0.1" max="5"',curtailment_threshold:'min="0"'}
 return (list||[]).map(f=>{
  if(f.key==='ac_schedule_rules'){
   const rules=JSON.parse(f.value)
   return '<div id="rules">'+rules.map(ruleEditor).join('')+'</div><div class="actions"><button id="add-rule">Add period</button><button class="app-action" data-action="settings_stage" data-setting-key="ac_schedule_rules">Stage weekly schedule</button></div>'
  }
  const steps={ev_factor:'0.01',kwh_per_soc:'0.01',spike_threshold:'0.01',negative_import_threshold:'0.01',curtailment_threshold:'0.01',charger_a:'1'}
  const step=steps[f.key]||(f.type==='time'?'':'any')
  return '<div class="field">'+input(f.label,'data-setting-key="'+esc(f.key)+'"',f.type||'number',f.value,(f.enabled?'':'disabled ')+(bounds[f.key]||'')+(step!==''?' step="'+step+'"':''))+'<button aria-label="Stage '+esc(f.label)+'" class="app-action" data-action="settings_stage" data-setting-key="'+esc(f.key)+'">Stage</button></div>'
 }).join('')
}
function ruleEditor(x){
 const days=['mon','tue','wed','thu','fri','sat','sun']
 return '<fieldset class="rule"><legend>Forecast period</legend><div class="days">'+days.map(d=>'<label class="inline"><input type="checkbox" value="'+d+'" '+(x.days.includes(d)?'checked':'')+'>'+d.toUpperCase()+'</label>').join('')+'</div><div class="pair">'+input('Start','data-time="start"','time',x.start_local)+input('End','data-time="end"','time',x.end_local)+'<label>Forecast<select>'+['heating','cooling','sustain'].map(m=>'<option '+(m===x.mode?'selected':'')+'>'+m+'</option>').join('')+'</select></label>'+input('Power (kW)','data-kw','number',x.kw,'min="0" max="3" step="any"')+'</div><button data-remove>Remove period</button></fieldset>'
}
function rules(){
 return all('.rule').map(r=>{
  const days=all('input:checked',r).map(x=>x.value),start_local=one('[data-time=start]',r).value,end_local=one('[data-time=end]',r).value
  if(!days.length||!start_local||!end_local)throw Error('Choose at least one day, start and end for each period.')
  return {days,start_local,end_local,mode:one('select',r).value,kw:num(one('[data-kw]',r))}
 })
}
const evField=k=>one('#ev-plan-form [data-key="'+k+'"]')
function method(){
 const soc=one('#ev-plan-form input:checked')?.value==='SOC'
 for(const k of ['target_soc','start_soc','duration_hours']){
  const x=evField(k);if(x)x.parentElement.hidden=k==='duration_hours'?soc:!soc
 }
}
function evValues(){
 const method=one('#ev-plan-form input:checked')?.value, start_iso=evField('start_iso')?.value
 if(!method||!start_iso)throw Error('Select a method and future start.')
 const soc=method==='SOC',start_soc=soc?num(evField('start_soc')):null,target_soc=soc?num(evField('target_soc')):null,duration_hours=soc?null:num(evField('duration_hours'))
 if(soc&&!(start_soc<target_soc))throw Error('Target EV SoC must exceed start EV SoC.')
 return {method,start_iso,start_soc,target_soc,duration_hours}
}
function evSummary(x){
 return x?join(localClock(x.start_iso),x.method==='SOC'?x.start_soc+'% EV SoC to '+x.target_soc+'% EV SoC':x.duration_hours+' hours'):'No plan staged in this view.'
}
function buildPlans(s){
 const ev=s.ev||{},ac=s.ac||{},set=s.settings||{}
 txt('ev-session',ev.session_state||'Session unknown')
 txt('ev-detail',join(ev.plan_status,period(ev.plan_window),count(ev.expected_energy_kwh)?ev.expected_energy_kwh+' kWh expected':'',count(ev.session_energy_kwh)?ev.session_energy_kwh.toFixed(1)+' kWh delivered':'',count(ev.measured_power_kw)?ev.measured_power_kw.toFixed(1)+' kW measured':'',ev.notification_state))
 txt('ev-plan-methods','Choose a start at least 3 minutes ahead. Stage to review, then commit.')
 txt('ev-draft',stagedEV?'Staged · '+evSummary(stagedEV.fields):evSummary(null))
 el('ev-plan-form').innerHTML=(s.forms?.ev||[]).map(f=>{
  const value=stagedEV?.fields?.[f.key]??f.value
  if(f.type==='radio')return '<fieldset class="radio-set"><legend>Plan by</legend>'+f.options.map(o=>'<label><input type="radio" name="ev-method" data-key="method" value="'+esc(o.value)+'" '+(o.value===value?'checked':'')+'>'+esc(o.label)+'</label>').join('')+'</fieldset>'
  if(f.type==='select')return '<label class="fullfield">'+esc(f.label)+'<select data-key="start_iso" '+(f.enabled?'':'disabled')+'>'+f.options.map(o=>'<option value="'+esc(o.value)+'" '+(o.value===value?'selected':'')+'>'+esc(o.label)+'</option>').join('')+'</select></label>'
  return input(f.label,'data-key="'+esc(f.key)+'"','number',value,'min="'+esc(f.min)+'" max="'+esc(f.max)+'" step="'+esc(f.step)+'"')
 }).join('')
 method()
 txt('ac-status',join(ac.status,ac.phase?'Metered phase '+ac.phase:''))
 const acWindows=join(ac.weather_errors,...(ac.schedule_windows||[]).map(x=>join(localClock(x.start)+' to '+localClock(x.end),x.mode,count(x.kw)?x.kw+' kW':'')))
 txt('ac-detail',acWindows||(ac.status==='Weather blocked'?'AC forecast unavailable':ac.status==='Forecast / schedule'?'No AC forecast periods scheduled':'AC forecast status unavailable'))
 el('ac-controls').innerHTML='<p class="detail">Today only · temporary forecast overrides</p>'+[['heat','Heating',ac.heating],['cool','Cooling',ac.cooling],['sustain','Sustain',ac.sustain]].map(([mode,label,on])=>
  '<div class="intent"><strong>'+label+' · '+(on===true?'on':on===false?'off':'unknown')+'</strong><div class="actions">'+button(on?'Turn off today':'Turn on today','ac_manual_override',{mode,enabled:!on},typeof on==='boolean')+'</div></div>').join('')+'<p class="detail">Heating and cooling reset at 09:00; sustain resets at 17:00.</p>'
 const legacyPeriods=set.active?.ac_schedule_summary&&set.active.ac_schedule_summary!=='No configured forecast periods'?'Existing AC forecast periods remain configured and are read-only here.':'No persisted AC forecast periods are configured.'
 txt('ac-cutoff-expl',join('Active morning switch-off assumption · '+(ac.cutoff_local||'unknown')+'. Forecast input only.',legacyPeriods))
 const weekly=(set.fields||[]).find(f=>f.key==='ev_schedule_rules')
 el('ev-weekly-schedule').innerHTML=weekly?weeklyEvEditor(weekly.value,set.active_ev_schedule_rules,s.forecast_model?.ev_schedule):'<p class="detail">Recurring EV forecast is unavailable in this backend snapshot.</p>'
 txt('plan-settings-note','Configuration edits are in Settings. EV plan changes are separate.')
}
function weeklyEvEditor(value,active,diagnostic){
 const days=['mon','tue','wed','thu','fri','sat','sun'],source=Array.isArray(value)?value:[]
 if(source.length!==7||source.some((r,i)=>r.day!==days[i]))return '<p class="detail">Weekly EV forecast settings are unavailable or incomplete.</p>'
 const readback=Array.isArray(active)&&active.length===7&&active.every((r,i)=>r.day===days[i])?active.map(r=>r.day.toUpperCase()+' '+(r.enabled?r.start_local+' · '+r.duration_hours+' h':'Off')).join(' / '):'Active applied schedule readback unavailable.'
 const detail=diagnostic&&typeof diagnostic==='object'?diagnostic:{},occurrences=Number.isInteger(detail.occurrences_in_covered_horizon)&&detail.occurrences_in_covered_horizon>=0?detail.occurrences_in_covered_horizon:null,issues=Array.isArray(detail.issues)?detail.issues:[],overrides=Array.isArray(detail.overridden_occurrences)?detail.overridden_occurrences:[]
 const issueText=issues.filter(x=>typeof x==='string').join(' · ')
 const occurrenceText=join(occurrences===null?'Covered occurrence count unavailable':`${occurrences} covered recurring occurrence${occurrences===1?'':'s'}`,issueText)
 const status=detail.status?String(detail.status):'Forecast occurrence status unavailable'
 const overrideText=overrides.filter(x=>typeof x==='string').join(' · ')||'No overlapping one-off plan override reported.'
 return '<div class="detail"><b>Applied schedule</b> · '+esc(readback)+'</div><div class="detail"><b>Forecast status</b> · '+esc(status)+'</div><div class="detail"><b>Covered occurrence</b> · '+esc(occurrenceText)+'</div><div class="detail"><b>One-off precedence</b> · '+esc(overrideText)+'</div><h4>Draft schedule</h4><div id="ev-weekly-rows">'+source.map(r=>'<div class="weekly-ev-row"><label class="inline"><input type="checkbox" data-ev-enabled="'+r.day+'" '+(r.enabled===true?'checked':'')+'> '+r.day.toUpperCase()+'</label>'+input('Start','data-ev-start="'+r.day+'"','time',r.start_local,'step="900"')+input('Duration (h)','data-ev-duration="'+r.day+'"','number',r.duration_hours,'min="0.5" max="24" step="0.5"')+'</div>').join('')+'</div><button class="app-action" data-action="settings_stage" data-setting-key="ev_schedule_rules">Stage weekly EV forecast</button><p class="detail">Unchecking a day keeps its time and duration. Only covered forecast intervals are used.</p><p class="detail">Apply commits all staged Settings drafts. Discard restores all staged Settings values. Neither commands the charger.</p>'
}
function buildControls(s){
 const ctrl=s.controller||{},man=s.manual||{},set=s.settings||{},b=s.battery||{},g=b.glide_payload
 const executorState=pending(s)||s.execution?.stage==='safe_pending'?'SAFE pending':ctrl.arm_requested!==true&&ctrl.release_complete===true?'Observer only · executor and heartbeat inactive':ctrl.state==='Armed'?'Executor active':s.execution?.stage==='safe_verified'?'SAFE verified':'Executor SAFE unverified'
 txt('control-status',join(s.mode==='observe-only'?'Observe only':'Operator '+(ctrl.arm_requested===true?'ARM':'DISARM'),executorState))
 txt('control-readback',observed(s))
 txt('control-reason',join(human(ctrl.reason),ctrl.arm_requested===true?'Operator ARM stays active while executor is in SAFE.':'',ctrl.authority_note))
 txt('manual',human(man.mode));txt('manual-detail',join('Selected profile',man.expires_at?'Expiry '+time(man.expires_at):'',ctrl.arm_requested!==true?'ARM before selecting a manual profile.':'Manual profiles use live physical safety and readback checks; Vo/Va prices are not required.'))
 const manualLabels={auto:'Automatic',self:'Self-consume',standby:'Standby',charge_pv:'Force Charge',export_pv:'Force Export'}
 el('manual-controls').innerHTML=['auto','self','standby','charge_pv','export_pv'].map(mode=>button(manualLabels[mode],'manual_dispatch',{mode})).join('')
 for(const x of all('#manual-controls button'))x.setAttribute('aria-pressed',String(JSON.parse(x.dataset.payload).mode===man.mode))
 el('active-settings').innerHTML=row('Backup reserve',set.active?.glide_enabled?'Glide enabled':'Scheduled reserve',set.active?.reserve_blocks?.map(x=>x.start_local+' · '+x.reserve_soc+'%').join(' / ')||'Schedule unavailable')+row('Normal sell cutoff',count(set.active?.sell_cutoff_percent)?set.active.sell_cutoff_percent+'%':'Unavailable')+row('Price thresholds',join(count(set.active?.spike_threshold)?'$'+Number(set.active.spike_threshold).toFixed(2):'Export unavailable',count(set.active?.negative_import_threshold)?'$'+Number(set.active.negative_import_threshold).toFixed(2)+' import':'Import unavailable'))+row('Curtailment threshold',count(set.active?.curtailment_threshold)?'$'+Number(set.active.curtailment_threshold).toFixed(2)+'/kWh':'Unavailable')+row('Solar forecast',join(set.active?.shading===true?'Shading correction on':set.active?.shading===false?'Shading correction off':'Shading unavailable',set.active?.adaptive===true?'Adaptive correction on':set.active?.adaptive===false?'Adaptive correction off':'Adaptive unavailable'))+row('EV calibration',join(count(set.active?.charger_a)?set.active.charger_a+' A':'',count(set.active?.ev_factor)?'Power '+Number(set.active.ev_factor).toFixed(2):'',count(set.active?.kwh_per_soc)?Number(set.active.kwh_per_soc).toFixed(2)+' kWh / 1% EV SoC':''))+row('Morning AC switch-off',set.active?.ac_cutoff_local||'Unavailable','Forecast input only')+row('AC forecast periods',set.active?.ac_schedule_summary||'Unavailable')
}
function buildSettings(s){
 const set=s.settings||{},b=s.battery||{},m=s.forecast_model||{},g=b.glide_payload
 txt('settings-asof',join('Snapshot '+time(s.as_of),'Edits stay local until each field is staged'))
 txt('glide','Active glide · '+(set.active?.glide_enabled?'On':'Off'))
 el('glide-enable').checked=g?.enabled===true
 el('reserve-settings-fields').innerHTML=(set.reserve_blocks||[]).map((x,i)=>'<div class="pair">'+input('Block '+(i+1)+' start','data-block-start="'+i+'"','time',x.start_local)+input('Reserve (%)','data-block-reserve="'+i+'"','number',x.reserve_soc,'min="2" max="40" step="1"')+'</div>').join('')+'<button class="app-action" data-action="settings_stage" data-setting-blocks="1">Stage reserve schedule</button>'
 el('cutoff-input').innerHTML=input('Sell cutoff (%)','id="cutoff-value"','number',set.sell_cutoff_percent,'min="0" max="100" step="1"')
 el('shade').checked=m.shading===true;el('adaptive').checked=m.adaptive===true
 el('threshold-settings').innerHTML=fields((set.fields||[]).filter(f=>['spike_threshold','negative_import_threshold','curtailment_threshold'].includes(f.key)))
 el('ev-settings-fields').innerHTML=fields(set.ev_fields)
 el('ac-settings-fields').innerHTML=fields((set.ac_fields||[]).filter(f=>f.key==='ac_cutoff_minutes'))
 el('settings-content').innerHTML='<b>Draft · '+esc(set.draft_status||'Unavailable')+'</b>'+row('Last update',set.last_result||'—')+row('Active reserve',set.active?.reserve_blocks?.map(x=>x.start_local+' '+x.reserve_soc+'%').join(' / ')||'Unavailable')+row('Draft reserve',(set.reserve_blocks||[]).map(x=>x.start_local+' '+x.reserve_soc+'%').join(' / ')||'Unavailable')+row('Draft sell cutoff',count(set.sell_cutoff_percent)?set.sell_cutoff_percent+'%':'Unavailable')+row('Draft thresholds',(set.fields||[]).filter(f=>['spike_threshold','negative_import_threshold','curtailment_threshold'].includes(f.key)).map(f=>f.label+' '+Number(f.value).toFixed(2)).join(' · ')||'Unavailable')+row('Draft solar forecast',[m.shading,m.adaptive].map(x=>typeof x==='boolean'?(x?'On':'Off'):'Unavailable').join(' / '))
}
function payload(b){
 const a=b.dataset.action,k=b.dataset.settingKey
 if(a==='ev_plan_stage')return {...evValues(),stage_token:state?.ev?.stage_token}
 if(a==='ev_plan_commit'){
  if(!stagedEV)throw Error('Stage these exact fields before committing.')
  if(JSON.stringify(evValues())!==JSON.stringify(stagedEV.fields))throw Error('Stage these exact fields before committing.')
  return {draft_token:stagedEV.draft_token}
 }
 if(a==='ev_plan_cancel')return {stage_token:state?.ev?.stage_token}
 if(a==='sell_cutoff')return {soc:num(el('cutoff-value'))}
 if(a==='pv_model')return {shading:el('shade').checked,adaptive:el('adaptive').checked}
 if(a==='backup_glide')return {enabled:el('glide-enable').checked,blocks:state.battery.glide_payload.blocks}
 if(b.dataset.settingBlocks)return {key:'reserve_blocks',value:[0,1,2].map(j=>{
  const start_local=one('[data-block-start="'+j+'"]').value
  if(!start_local)throw Error('Choose all three block start times.')
  return {start_local,reserve_soc:num(one('[data-block-reserve="'+j+'"]'))}
 })}
 if(k){
  if(k==='ev_schedule_rules')return {key:k,value:['mon','tue','wed','thu','fri','sat','sun'].map(day=>({day,enabled:one('[data-ev-enabled="'+day+'"]')?.checked===true,start_local:one('[data-ev-start="'+day+'"]')?.value||'',duration_hours:num(one('[data-ev-duration="'+day+'"]'))}))}
  if(k==='ac_schedule_rules')return {key:k,value:rules()}
  const x=one('input[data-setting-key="'+CSS.escape(k)+'"]')
  if(k==='ac_cutoff_minutes'){
    if(!x?.value)return {key:k,value:450}
    if(!x.checkValidity())throw Error('Enter a valid morning switch-off time.')
    const [h,m]=x.value.split(':').map(Number);return {key:k,value:h*60+m}
  }
  return {key:k,value:num(x)}
 }
 return JSON.parse(b.dataset.payload||'{}')
}
const pages=['overview','workspace','plans','reserve','settings','health']
let panel='',state=null,online=false,seq=0,writing=false,loading=false,stagedEV=null,edited=false
const editCache={},dirtyCache={}
const editable=()=>panel==='plans'||panel==='settings'
function editKey(x){if(x.id)return 'id:'+x.id;for(const a of ['data-key','data-setting-key','data-block-start','data-block-reserve','data-ev-enabled','data-ev-start','data-ev-duration']){const v=x.getAttribute(a);if(v!==null)return a+':'+v+(x.type==='radio'?':'+x.value:'')}return null}
function editGroup(k){return k.startsWith('data-key:')?'ev':'settings'}
function editToken(group,s){return group==='ev'?s?.ev?.stage_token:s?.settings?.draft_token}
function rememberEdit(key,x,s){const k=editKey(x);if(!k)return;const saved=editCache[key]||(editCache[key]={}),group=editGroup(k);saved[k]={value:x.value,checked:x.checked,token:editToken(group,s)};dirtyCache[key]=true}
function stashEdits(key){if(editable()&&edited)dirtyCache[key]=!!Object.keys(editCache[key]||{}).length}
function clearEditCache(key){delete editCache[key];delete dirtyCache[key]}
function clearStagedEdit(a,b,p){
 if(a==='settings_apply'||a==='settings_restore'){for(const key of ['settings','plans']){const saved=editCache[key]||{};for(const k of Object.keys(saved))if(editGroup(k)==='settings')delete saved[k];dirtyCache[key]=!!Object.keys(saved).length}return}
 let remove=[]
 if(['ev_plan_stage','ev_plan_commit','ev_plan_cancel'].includes(a))remove=['data-key:']
 else if(a==='settings_stage'){
  if(p.key==='ev_schedule_rules')remove=['data-ev-enabled:','data-ev-start:','data-ev-duration:']
  else if(p.key==='reserve_blocks')remove=['data-block-start:','data-block-reserve:']
  else remove=['data-setting-key:'+p.key]
 }else if(a==='backup_glide')remove=['id:glide-enable']
 else if(a==='sell_cutoff')remove=['id:cutoff-value']
 else if(a==='pv_model')remove=['id:shade','id:adaptive']
 const saved=editCache[panel];if(saved){for(const prefix of remove)for(const k of Object.keys(saved))if(k===prefix||prefix.endsWith(':')&&k.startsWith(prefix))delete saved[k];dirtyCache[panel]=!!Object.keys(saved).length}
}
function rebaseSettingsEdits(oldToken,newToken){if(typeof newToken!=='string'||!newToken)return;for(const saved of Object.values(editCache))for(const [k,v] of Object.entries(saved))if(editGroup(k)==='settings'&&v.token===oldToken)v.token=newToken}
function invalidateStaleEdits(s){let stale=false;for(const [key,saved] of Object.entries(editCache)){for(const [k,v] of Object.entries(saved)){if(v.token!==editToken(editGroup(k),s)){delete saved[k];stale=true}}dirtyCache[key]=!!Object.keys(saved).length}return stale}
function restoreEdits(key){edited=false;const saved=editCache[key];if(!saved)return false;const controls=all('#'+key+' input,#'+key+' select,#'+key+' textarea');let invalidStart=false;for(const x of controls){const k=editKey(x),v=saved[k];if(!v)continue;if(x.tagName==='SELECT'&&!Array.from(x.options||[]).some(o=>o.value===v.value)){x.selectedIndex=-1;delete saved[k];invalidStart=true;continue}x.value=v.value;if(x.type==='checkbox'||x.type==='radio')x.checked=v.checked}edited=!!Object.keys(saved).length;dirtyCache[key]=edited;return invalidStart}
function notice(text,error=false){
 const n=el('notice');n.hidden=!text;txt('result',text||'');n.classList.toggle('warn',error)
}
function allowed(b){
 const a=b.dataset.action,s=state
 if(!s||s.mode!=='commissioning'||!s.capabilities?.includes(a))return false
 if(a==='release')return true
 if(!online||pending(s))return false
 const armed=s.controller?.state==='Armed'
 if(a==='arm')return s.controller?.state==='Disarmed'&&s.controller?.arm_requested!==true
 if(a==='settings_apply')return s.settings?.draft_status==='Changed'&&!Object.values(editCache).some(saved=>Object.keys(saved).some(k=>editGroup(k)==='settings'))
 if(a==='settings_restore')return s.settings?.draft_status==='Changed'
 if(a==='manual_dispatch'&&s.controller?.arm_requested!==true)return false
 if(a==='ev_plan_commit')return !!stagedEV
 if(a==='ev_plan_stage')return !!evField('start_iso')?.value
 if(a==='backup_glide')return typeof s.battery?.glide_payload?.enabled==='boolean'
 if(a==='pv_model')return [s.forecast_model?.shading,s.forecast_model?.adaptive].every(x=>typeof x==='boolean')
 return true
}
function gate(){
 all('.app-action').forEach(b=>{
  const ok=allowed(b)
  b.disabled=writing||!ok||(loading&&b.dataset.action!=='release')
  b.title=ok?'':'Unavailable in this controller or draft state'
 })
 all('[data-refresh]').forEach(b=>b.disabled=writing||loading)
}
function renderPage(s){
 txt('subtitle',(s.mode==='observe-only'?'Observe only':(s.controller?.arm_requested===true?(s.controller?.state==='Armed'?'ARM · Executor active':'ARM · SAFE'):(s.controller?.state||'Unknown'))))
 txt('link-status',pending(s)?'SAFE pending':editable()?'Snapshot':s.mode==='observe-only'?'Read only':'Connected')
 el('link-status').classList.toggle('error',pending(s))
 el('stale-banner').hidden=true
 if(editable()){
  edited=false
  txt(panel+'-asof',join('Snapshot '+time(s.as_of),'Refresh to discard local edits',s.mode==='observe-only'?'Read only':''))
  if(panel==='plans')buildPlans(s);else buildSettings(s)
  const stale=invalidateStaleEdits(s),expired=restoreEdits(panel)
  if(panel==='plans')method()
  if(stale||expired)notice(stale?'Server draft changed. Conflicting local edits were discarded; review the current values before staging.':'Selected EV start is no longer available. Choose a new start.',true)
  all('#'+panel+' input,#'+panel+' select,#'+panel+' [data-remove],#'+panel+' #add-rule').forEach(x=>{if(s.mode!=='commissioning')x.disabled=true})
 }else {if(panel==='reserve')buildControls(s);renderStatus(s)}
}
function unavailable(reason){
 online=false
 txt('link-status','Offline');el('link-status').classList.add('error')
 const n=el('stale-banner');n.hidden=false
 n.textContent='Refresh failed ('+reason+'). Showing the last snapshot. No current recommendation or verified device status.'
 if(!editable()){
  txt('preview','Unavailable');txt('preview-detail','Waiting for a successful refresh.')
  txt('market','Unavailable');txt('market-detail','No current confirmed price pair.')
  txt('dispatch','Connection unavailable')
  txt('decision','Unavailable');txt('decision-detail','');txt('controller','Unknown')
  txt('release','Unknown');txt('readback','Unknown');txt('readback-detail','')
  el('chart-unavailable').hidden=false;txt('chart-unavailable','Refresh failed · chart retains the last timestamped snapshot')
 }
}
async function fetchState(){
 const abort=new AbortController(),timer=setTimeout(()=>abort.abort(),12000)
 try{
  const r=await fetch('./api/state',{cache:'no-store',signal:abort.signal})
  if(!r.ok)throw Error('state '+r.status)
  const s=await r.json()
  if(!Number.isFinite(epoch(s?.as_of))||!s.controller||!Array.isArray(s.capabilities))throw Error('incomplete snapshot')
  if(state&&epoch(s.as_of)<epoch(state.as_of))throw Error('out-of-order snapshot')
  return s
 }finally{clearTimeout(timer)}
}
async function refresh(auto=false){
 if(auto&&(editable()||loading||writing||document.hidden))return false
 const ticket=++seq
 loading=true;gate()
 try{
  const s=await fetchState()
  if(ticket!==seq)return false
  const receivedAt=Date.now()
  state=s;online=true;renderPage(s)
  if(!editable())requestAnimationFrame(()=>{if(ticket===seq)txt('browser-rendered','Rendered '+time(Date.now()/1000)+' · '+(Date.now()-receivedAt)+' ms after receipt')})
  return true
 }catch(e){if(ticket===seq)unavailable(e.message);return false}
 finally{if(ticket===seq){loading=false;gate()}}
}
function feedback(a,p,s,msg,status){
 const c=s.controller||{},read=observed(s)
 if(a==='release'){
  if(status==='already_disarmed')return join('Already disarmed','Prior SAFE readback is historical; no new device readback was requested.')
  if(pending(s)||c.state!=='Disarmed')return 'Release pending · '+read
  return join('Disarmed',c.reason==='SAFE_VERIFIED'?'Controller reports SAFE verified':'SAFE not verified',read)
 }
 if(a==='arm')return join('Controller '+(c.state||'unknown'),human(c.reason),read)
 if(a==='manual_dispatch')return join('Operator '+(c.arm_requested===true?'ARM':'DISARM')+' · selected '+human(s.manual?.mode),s.manual?.expires_at?'Expiry '+time(s.manual.expires_at):'',c.state==='Armed'?'Executor active':'Executor SAFE',human(c.reason),read)
 if(a==='ev_plan_commit'||a==='ev_plan_cancel')return join(s.ev?.plan_status,period(s.ev?.plan_window),'Forecast only')
 if(a==='settings_apply')return join('Settings saved','Draft '+s.settings?.draft_status)
 return msg||'Request accepted · check current state'
}
async function act(b){
 if(writing||b.disabled||!allowed(b))return
 let p
 try{p=payload(b)}catch(e){notice(e.message,true);return}
 stashEdits(panel)
 const a=b.dataset.action
 if(['settings_stage','settings_apply','settings_restore','backup_glide','sell_cutoff','pv_model'].includes(a)){
  if(typeof state?.settings?.draft_token!=='string'||!state.settings.draft_token){notice('Draft version unavailable. Refresh before retrying.',true);return}
  p={...p,draft_token:state.settings.draft_token}
 }
 if(a==='settings_apply'&&Object.values(editCache).some(saved=>Object.keys(saved).some(k=>editGroup(k)==='settings'))){notice('Stage the remaining edits, or refresh that view to discard them, before applying settings.',true);return}
 writing=true;seq++;loading=false;gate()
 notice(a==='release'?'Requesting release…':'Sending request…')
 
 const abort=new AbortController()
 let sent=false,timer
 try{
  if(a!=='release'){
   const current=await fetchState()
   const selected=x=>JSON.stringify([x.mode,x.controller?.state,x.controller?.arm_requested,x.manual,x.settings?.revision])
   const drafts=x=>JSON.stringify([x.settings,x.battery?.glide_payload,x.forecast_model?.shading,x.forecast_model?.adaptive])
   if(pending(current)||!current.capabilities.includes(a)||selected(current)!==selected(state)||
     (a.startsWith('settings_')||['backup_glide','sell_cutoff','pv_model','ev_plan_commit'].includes(a))&&drafts(current)!==drafts(state)||
     (a==='ac_control'&&current.ac?.[{heat:'heating',cool:'cooling',sustain:'sustain'}[p.mode]]!==state.ac?.[{heat:'heating',cool:'cooling',sustain:'sustain'}[p.mode]])){
      online=false;notice('State changed. Nothing sent. Review your edits and refresh before retrying.',true);return
   }
  }
  sent=true;timer=setTimeout(()=>abort.abort(),12000)
  const r=await fetch('./api/action',{method:'POST',headers:{'Content-Type':'application/json','X-App-CSRF':CSRF},signal:abort.signal,body:JSON.stringify({action:a,payload:p})})
  const obj=await r.json()
  if(!r.ok||obj.accepted===false){
   if(a==='release'&&obj.status==='safe_pending'){await refresh();notice('Release pending · SAFE not verified. Check readback before retrying.',true);return}
   if(r.status===409&&obj.status==='draft_conflict'){
    if(a==='ev_plan_stage'||a==='ev_plan_commit'||a==='ev_plan_cancel')stagedEV=null
    await refresh();notice((obj.message||'Draft changed in another tab. No plan was changed.')+' Review the refreshed values before retrying.',true);return
   }
   notice((obj.error||obj.message||'Request failed')+' · Check status before retrying.',true)
   if(r.status===403||r.status>=500||a==='release')online=false
   return
  }
  clearStagedEdit(a,b,p)
  if(typeof obj.settings_draft_token==='string')rebaseSettingsEdits(p.draft_token,obj.settings_draft_token)
  if(a==='ev_plan_stage'){
   if(typeof obj.draft_token!=='string'||!obj.draft_token){stagedEV=null;notice('Server did not return the staged EV draft token. No plan was committed.',true);await refresh();return}
   const {stage_token,...fields}=p;stagedEV={fields,draft_token:obj.draft_token}
  }
  if(a==='ev_plan_commit'||a==='ev_plan_cancel')stagedEV=null
  if(!(await refresh())){notice('Request accepted. Updated state unavailable. Refresh before retrying.',true);return}
  notice(feedback(a,p,state,obj.message,obj.status),pending(state))
 }catch(e){online=false;notice((sent?'Result unknown. Refresh before retrying. ':'Check failed. Nothing sent. Review and refresh. ')+e.message,true)}
 finally{clearTimeout(timer);writing=false;gate()}
}
function navigate(key,first=false){
 if(!pages.includes(key)||writing)return
 if(!first&&key===panel)return
 if(!first)stashEdits(panel)
 panel=key;edited=false
 all('.panel').forEach(p=>p.classList.toggle('active',p.id===panel))
 all('nav a[data-panel]').forEach(n=>{const on=n.dataset.panel===panel;n.classList.toggle('active',on);if(on)n.setAttribute('aria-current','page');else n.removeAttribute('aria-current')})
 history.replaceState(null,'','#'+panel)
 window.scrollTo(0,0);notice('');refresh()
}
document.addEventListener('click',e=>{
 const tab=e.target.closest('nav a[data-panel],[data-jump]')
 if(tab){e.preventDefault();navigate(tab.dataset.panel||tab.dataset.jump);return}
 const b=e.target.closest('button')
 if(!b||b.disabled||writing)return
 if(b.id==='dismiss'){notice('');return}
 if(b.hasAttribute('data-refresh')){clearEditCache(panel);edited=false;notice('');refresh();return}
 if(b.id==='add-rule'){
  if(all('.rule').length>=20){notice('Up to 20 forecast periods.',true);return}
  el('rules').insertAdjacentHTML('beforeend',ruleEditor({days:[],mode:'cooling'}));edited=true;return
 }
 if(b.hasAttribute('data-remove')){b.closest('.rule').remove();edited=true;return}
 if(b.dataset.action)act(b)
})
function change(e){
 if(!editable())return
 edited=true
 if(e.target.name==='ev-method'){for(const x of all('#ev-plan-form input[name=ev-method]'))rememberEdit(panel,x,state);method()}else rememberEdit(panel,e.target,state)
 gate()
}
document.addEventListener('input',change);document.addEventListener('change',change)
window.addEventListener('resize',()=>{if(panel==='workspace'&&online&&state)chart(state.history,state.timeline,epoch(state.as_of)/1000,state.reserve_schedule||[],state.battery?.soc_percent,state.battery?.reserve_percent)})
navigate(pages.includes(location.hash.slice(1))?location.hash.slice(1):(window.matchMedia('(min-width: 1024px)').matches?'workspace':'overview'),true)
setInterval(()=>{if(!editable())refresh(true)},5000)

</script></body></html>'''.replace("__TOKEN__", token)
    return page.encode("utf-8")



class NativeDashboardRuntime:
    """UI adapter for exactly one existing Runtime/Controller pair.

    The adapter never constructs a Controller, reads a gateway, or sends a device
    command. Mutations run under the Runtime's existing Controller lock; executor
    operations use its public methods, while forecast/UI state uses existing
    Runtime methods and app-owned SQLite.
    """
    ACTIONS=set(ACTION_KEYS)
    DAYS=("mon","tue","wed","thu","fri","sat","sun")

    @classmethod
    def _json_safe(cls,value):
        """Convert decision timestamps at the presentation boundary only."""
        if isinstance(value,datetime):
            if value.tzinfo is None or value.utcoffset() is None:
                raise ValueError("dashboard datetime must be timezone-aware")
            return value.isoformat()
        if isinstance(value,dict):
            return {key:cls._json_safe(item) for key,item in value.items()}
        if isinstance(value,(list,tuple)):
            return [cls._json_safe(item) for item in value]
        return value

    def __init__(self,app):
        import secrets
        self.app=app
        self.controller=app.ctrl
        self.source=app.source
        self.db=app.j.db
        self.zone=ZoneInfo(app.source.settings.timezone_name)
        self.ev_draft=None
        # The controller keeps its last completed decision while a later
        # slot may still be awaiting resolver completion. Cache only a genuine
        # completed record so that later pending status never borrows it.
        self._last_completed_va=None
        # Display-only copy of the latest validated physical precompute. It is
        # never read by Runtime/Controller and never becomes dispatch input.
        self._last_completed_vo_display=None
        self.ev_stage_token=secrets.token_urlsafe(32)
        # Draft edits are optimistic and scoped to this live dashboard adapter.
        # The opaque token rotates after every mutation and after process
        # restart, so a second tab or an old page cannot apply a stale draft.
        self.draft_token=secrets.token_urlsafe(32)
        self.last_settings_result="No settings changes staged"
        self.db.execute("CREATE TABLE IF NOT EXISTS app_settings (id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL, payload TEXT NOT NULL, updated_at REAL NOT NULL)")
        self.db.execute("CREATE TABLE IF NOT EXISTS app_action_audit (seq INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, action TEXT NOT NULL, payload TEXT NOT NULL, result TEXT NOT NULL, message TEXT NOT NULL)")
        self.db.commit()
        row=self.db.execute("SELECT revision,payload FROM app_settings WHERE id=1").fetchone()
        # Older payloads contain only policy, forecast and EV calibration;
        # preserve their actual built-in dispatch threshold on first load.
        dispatch=app.dispatch or app.preview_dispatch
        self.active_curtailment=_curtailment_value(
            dispatch.curtailment_threshold_aud_kwh if dispatch is not None else .01)
        if row is None:
            self.active_calibration=self._calibration_from_runtime()
            self.source.settings=self._forecast_with(self.source.settings,
                ev_schedule_kw=self._calibrated_kw(self.active_calibration))
            payload=self._settings_json(app.source.policy,app.source.settings,self.active_calibration,self.active_curtailment)
            with self.db:self.db.execute("INSERT INTO app_settings VALUES(1,1,?,?)",(payload,app.peer.t))
            self.settings_revision=1
        else:
            self.settings_revision=int(row[0])
            policy,settings,cal=self._settings_from_json(row[1])
            self.source.policy,self.source.settings=policy,settings
            self.active_calibration=cal
            saved=json.loads(row[1])
            self.active_curtailment=_curtailment_value(
                saved.get("curtailment_threshold_aud_kwh",self.active_curtailment))
        # The dashboard is constructed before the native input worker starts.
        # Restore both immutable dispatch settings before any new calculation.
        self._install_curtailment(self._dispatch_with_curtailment(self.active_curtailment))
        self.draft_curtailment=self.active_curtailment
        self.app.local.l.update(self.active_calibration)
        self.draft_policy=self.source.policy
        self.draft_settings=self.source.settings
        self.draft_calibration=dict(self.active_calibration)
        self.app.local.save()

    def _calibration_from_runtime(self):
        l=self.app.local.l
        return {"charger_a":float(l.get("charger_a",26.0)),
            "factor":float(l.get("factor",.97)),
            "kwh_per_soc":float(l.get("kwh_per_soc",1.25))}

    @staticmethod
    def _settings_json(policy,settings,calibration,curtailment=None):
        data={"policy":asdict(policy),"forecast":asdict(settings),
            "ev_calibration":calibration}
        if curtailment is not None:
            data["curtailment_threshold_aud_kwh"]=_curtailment_value(curtailment)
        return json.dumps(data,allow_nan=False,separators=(",",":"),sort_keys=True)

    def _dispatch_with_curtailment(self,value):
        value=_curtailment_value(value)
        return tuple(replace(settings,curtailment_threshold_aud_kwh=value)
                     if settings is not None else None
                     for settings in (self.app.dispatch,self.app.preview_dispatch))

    def _install_curtailment(self,settings):
        """Publish the validated immutable settings to both resolver paths."""
        dispatch,preview=settings
        app=self.app;c=self.controller
        app.dispatch=c.dispatch=dispatch
        app.preview_dispatch=preview

    @staticmethod
    def _settings_from_json(raw):
        from host import Policy
        from forecaster import ForecastSettings
        data=json.loads(raw)
        p=dict(data["policy"]);p["blocks"]=tuple(tuple(x) for x in p["blocks"])
        f=dict(data["forecast"])
        # Version 1.0.0 persisted these detector-only preferences. Native EV
        # metering supersedes them; ignore only retired keys, never other settings.
        f.pop("ev_detection_threshold_kw",None)
        f.pop("ev_detection_hold_seconds",None)
        for k in ("base_load_profile_kw","pv_shading_horizon_azimuth_deg","pv_shading_horizon_altitude_deg","ac_schedule_rules"):
            f[k]=tuple(tuple(x) if isinstance(x,list) else x for x in f.get(k,()))
        if "ev_schedule_rules" in f:
            f["ev_schedule_rules"]=tuple(tuple(x) if isinstance(x,(list,tuple)) else x for x in f["ev_schedule_rules"])
        cal=data["ev_calibration"]
        if set(cal)!={"charger_a","factor","kwh_per_soc"}:raise ValueError("EV calibration settings schema")
        if not 1<=float(cal["charger_a"])<=40 or not .9<=float(cal["factor"])<=1 or not .1<=float(cal["kwh_per_soc"])<=5:raise ValueError("EV calibration settings range")
        policy=Policy(**p);settings=ForecastSettings(**f)
        factor=float(cal["factor"]);factor=factor if .9<=factor<=1 else .97
        settings=replace(settings,ev_schedule_kw=round(min(7.3,float(cal["charger_a"])*factor*.24),3))
        return policy,settings,{k:float(v) for k,v in cal.items()}

    def _audit(self,action,payload,result,message):
        at=float(self.app.peer.t)
        safe_payload={k:v for k,v in payload.items() if k!="draft_token"}
        safe=json.dumps(safe_payload,allow_nan=False,separators=(",",":"),sort_keys=True)
        with self.db:self.db.execute("INSERT INTO app_action_audit(at,action,payload,result,message) VALUES(?,?,?,?,?)",(at,action,safe,result,str(message)[:240]))
        rows=self.db.execute("SELECT seq,at,action,result,message FROM app_action_audit ORDER BY seq DESC LIMIT 100").fetchall()
        if len(rows)>=100:
            cutoff=rows[-1][0]
            with self.db:self.db.execute("DELETE FROM app_action_audit WHERE seq<?",(cutoff,))

    @staticmethod
    def _blocks_ui(blocks):
        return [{"start_local":f"{int(m)//60:02d}:{int(m)%60:02d}","reserve_soc":round(float(v)*100)} for m,v in blocks]

    @classmethod
    def _blocks_parse(cls,blocks):
        if not isinstance(blocks,list) or len(blocks)!=3:raise ValueError("exactly three reserve blocks are required")
        out=[]
        for x in blocks:
            if not isinstance(x,dict) or set(x)!={"start_local","reserve_soc"}:raise ValueError("invalid reserve block")
            t=datetime.strptime(x["start_local"],"%H:%M");v=x["reserve_soc"]
            if type(v) not in (int,float) or not isfinite(float(v)):raise ValueError("reserve SOC must be finite")
            out.append((t.hour*60+t.minute,float(v)/100.0))
        return tuple(out)

    @classmethod
    def _rules_parse(cls,rules):
        if not isinstance(rules,list) or len(rules)>20:raise ValueError("AC schedule must contain at most 20 rules")
        out=[]
        for x in rules:
            if not isinstance(x,dict) or set(x)!={"days","start_local","end_local","mode","kw"}:raise ValueError("AC rule fields must be days, start_local, end_local, mode and kw")
            if not isinstance(x["days"],list) or not x["days"] or any(d not in cls.DAYS for d in x["days"]) or len(set(x["days"]))!=len(x["days"]):raise ValueError("invalid AC schedule days")
            start=datetime.strptime(x["start_local"],"%H:%M");end=datetime.strptime(x["end_local"],"%H:%M")
            if x["mode"] not in {"heating","cooling","sustain"} or type(x["kw"]) not in (int,float) or not isfinite(float(x["kw"])) or not 0<=float(x["kw"])<=3:raise ValueError("invalid AC schedule mode or kW")
            mask=sum(1<<cls.DAYS.index(d) for d in x["days"])
            out.append((mask,start.hour*60+start.minute,end.hour*60+end.minute,x["mode"],float(x["kw"])))
        return tuple(out)

    @classmethod
    def _rules_ui(cls,rules):
        out=[]
        for mask,start,end,mode,kw in rules:
            out.append({"days":[d for n,d in enumerate(cls.DAYS) if int(mask)&(1<<n)],
                "start_local":f"{int(start)//60:02d}:{int(start)%60:02d}",
                "end_local":f"{int(end)//60:02d}:{int(end)%60:02d}","mode":mode,"kw":float(kw)})
        return out

    @classmethod
    def _ev_schedule_parse(cls,rules):
        from forecaster import EV_SCHEDULE_DAYS,ForecastSettings
        if not isinstance(rules,list) or len(rules)!=7:raise ValueError("EV weekly schedule must contain seven rows")
        out=[]
        for index,row in enumerate(rules):
            if not isinstance(row,dict) or set(row)!={"day","enabled","start_local","duration_hours"}:
                raise ValueError("EV weekly row fields must be day, enabled, start_local and duration_hours")
            day,enabled,start,duration=(row["day"],row["enabled"],row["start_local"],row["duration_hours"])
            if day!=EV_SCHEDULE_DAYS[index] or type(enabled) is not bool:raise ValueError("EV rows must be Monday through Sunday and enabled must be boolean")
            if not isinstance(start,str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d",start):raise ValueError("EV start must be strict HH:mm local time")
            minute=int(start[3:5])
            if minute not in (0,15,30,45):raise ValueError("EV start must be on a 15-minute boundary")
            if type(duration) not in (int,float) or not isfinite(float(duration)) or not .5<=float(duration)<=24 or abs(float(duration)*2-round(float(duration)*2))>1e-9:
                raise ValueError("EV duration must be 0.5–24 hours in 0.5-hour steps")
            out.append((day,enabled,start,float(duration)))
        # Reuse the model validator; no partially accepted row set can enter a draft.
        ForecastSettings(ev_schedule_rules=tuple(out))
        return tuple(out)

    @staticmethod
    def _ev_schedule_ui(rules):
        return [{"day":day,"enabled":bool(enabled),"start_local":start,"duration_hours":float(duration)}
                for day,enabled,start,duration in rules]

    def _policy_with(self,base,**changes):
        from host import Policy
        values={"blocks":base.blocks,"glide":base.glide,"cutoff":base.cutoff,"negative":base.negative,"spike":base.spike}
        values.update(changes);return Policy(**values)

    def _forecast_with(self,base,**changes):
        from forecaster import ForecastSettings
        return replace(base,**changes)

    def _calibrated_kw(self,cal=None):
        c=cal or self.draft_calibration
        factor=float(c["factor"]);factor=factor if .9<=factor<=1 else .97
        return round(min(7.3,float(c["charger_a"])*factor*.24),3)

    def _require_draft_token(self,token):
        if not isinstance(token,str) or not hmac.compare_digest(token,self.draft_token):
            raise DraftConflict("Settings draft changed; refresh state before editing or applying it")
        row=self.db.execute("SELECT revision FROM app_settings WHERE id=1").fetchone()
        if row is None or int(row[0])!=self.settings_revision:
            raise DraftConflict("Active settings changed elsewhere; refresh state before continuing")

    def _rotate_draft_token(self):
        import secrets
        self.draft_token=secrets.token_urlsafe(32)

    def _require_ev_stage_token(self,token):
        if not isinstance(token,str) or not hmac.compare_digest(token,self.ev_stage_token):
            raise DraftConflict("EV stage token is stale or missing; no EV plan was changed. Refresh and review before staging again.")

    def _require_ev_draft_token(self,token):
        current=self.ev_draft.get("draft_token") if isinstance(self.ev_draft,dict) else None
        if not isinstance(token,str) or not isinstance(current,str) or not hmac.compare_digest(token,current):
            raise DraftConflict("EV staged draft is stale or missing; no EV plan was changed. Refresh and stage the intended plan again.")

    def _rotate_ev_stage_token(self):
        self.ev_stage_token=secrets.token_urlsafe(32)

    @staticmethod
    def _profile_dict(target):
        if target is None:return None
        return {"mode":target.mode,"export":target.export,"pcs":target.pcs,
                "charge":target.charge,"discharge":target.discharge}

    @staticmethod
    def _selection_summary(record):
        if not isinstance(record,dict):return {"status":"unavailable","intent":None,"quantity_kwh":None}
        decision=record.get("decision") if isinstance(record.get("decision"),dict) else {}
        intent=decision.get("intent")
        intent=getattr(intent,"value",intent)
        return {"status":"recorded_selection" if intent else "unavailable",
            "intent":intent,"quantity_kwh":decision.get("quantity_kwh"),
            "reason":decision.get("explanation"),"reason_code":decision.get("reason_code"),
            "market_slot":record.get("slot_start"),
            "quantities":{k:record.get(v) for k,v in (("Q1","q1_kwh"),("Q2","q2_kwh"),("Q3","q3_kwh"),("Q4","q4_kwh"))}}

    @staticmethod
    def _safe_fields(fields):
        expected={"mode":"self","export":0.0,"pcs":12.0,"charge":16.8,"discharge":19.2}
        try:
            return (all(k in fields for k in expected) and fields.get("mode")=="self" and
                    all(abs(float(fields[k])-float(expected[k]))<.1 for k in ("export","pcs","charge","discharge")))
        except (TypeError,ValueError,OverflowError):return False

    def _release_reply(self):
        c=self.controller
        if (not self.app.arm_requested and
                (bool(getattr(self.app,"release_complete",False)) or bool(getattr(c,"released",False))) and
                not bool(getattr(c,"release_pending",False))):
            return ActionReply(200,{"accepted":True,"completed":True,"status":"already_disarmed",
                "message":"Already disarmed; any prior SAFE readback is historical. No device read or write was performed.",
                "controller_authority":"disarmed","execution":{"stage":"already_disarmed",
                    "safety_pending":False,"profile":None},
                "readback":{"verified":False,"fresh":False,"historical":True,
                    "note":"No device read or write was performed; prior SAFE verification is historical."}})
        verified=bool(c.release())
        snap=c.readback_snapshot()
        verified=verified and not c.safety_pending and self._safe_fields(snap.get("fields",{}))
        evidence={"verified":bool(verified),
            "observed_at_monotonic":snap.get("observed_at"),
            "fields":dict(snap.get("fields",{})),
            "note":"Fresh SAFE readback after the release request." if verified else
                   "Last cached values only; SAFE is not verified."}
        if not verified:
            body={"accepted":False,"completed":False,"status":"safe_pending",
                "message":"Release requested; device SAFE has not been verified.",
                "controller_authority":"disarmed","execution":{"stage":"safe_pending",
                    "safety_pending":True,"profile":None},"readback":evidence}
            raise ActionPending(body["message"],body)
        return ActionReply(200,{"accepted":True,"completed":True,"status":"safe_verified",
            "message":"SAFE verified by fresh device readback; controller disarmed.",
            "controller_authority":"disarmed","execution":{"stage":"safe_verified",
                "safety_pending":False,"profile":{"mode":"self","export":0.0,
                    "pcs":12.0,"charge":16.8,"discharge":19.2}},"readback":evidence})

    def _stage_ev(self,payload):
        method=payload["method"]
        start_dt=datetime.fromisoformat(payload["start_iso"])
        if start_dt.utcoffset() is None:raise ValueError("EV start requires timezone offset")
        start=start_dt.timestamp();now=float(self.app.peer.t)
        if start<now+180:raise ValueError("Choose a local start at least three minutes ahead")
        if start>now+24*3600 or abs(start/900-round(start/900))>1e-8:
            raise ValueError("Choose a 15-minute local start within the next 24 hours")
        charger_kw=self._calibrated_kw(self.active_calibration)
        if charger_kw<=0:raise ValueError("calibrated EV power unavailable")
        if method=="SOC":
            s0=float(payload["start_soc"]);target=float(payload["target_soc"])
            kwh_per_soc=float(self.active_calibration["kwh_per_soc"])
            if not 0<=s0<target<=100 or not .1<=kwh_per_soc<=5:raise ValueError("SOC inputs are outside the V5 range")
            energy=(target-s0)*kwh_per_soc
            duration=energy/charger_kw
            if not 0<duration<=24:raise ValueError("SOC target requires more than 24 hours")
            end=start+duration*3600
        else:
            duration=float(payload["duration_hours"])
            if not 0.5<=duration<=24 or abs(duration*2-round(duration*2))>1e-9:raise ValueError("duration must use 0.5-hour increments from 0.5 to 24 hours")
            energy=duration*charger_kw;end=start+duration*3600;s0=target=None
        return {"method":method,"start":start,"end":end,"charger_kw":charger_kw,
            "expected_energy_kwh":round(energy,1),"start_soc":s0,"target_soc":target,"duration_hours":duration}

    def _dispatch(self,action,payload):
        app=self.app;c=self.controller
        if action=="arm":c.arm();return "Native controller armed"
        if action=="release":return self._release_reply()
        if action=="sim_step":
            from runtime_types import Fake
            if not isinstance(c.dev,Fake):
                raise PermissionError("sim_step is available only with the isolated Fake gateway")
            if not c.armed:raise ValueError("Arm the native controller before a simulated step")
            from runtime import frames
            t=app.peer.t+15
            app.step(t,frames(t).items())
            snap=c.readback_snapshot()
            return ActionReply(200,{"accepted":True,"completed":True,"status":"simulated_step",
                "message":"Simulation step completed on the isolated Fake gateway; no HA device operation was made.",
                "gateway":"isolated_fake","selected_intent":self._selection_summary(c.last_decision_snapshot()),
                "execution":{"stage":"fake_gateway","safety_pending":c.safety_pending,
                    "armed":c.armed,"profile":self._profile_dict(c.last_intended_target)},
                "readback":{"observed_at_monotonic":snap.get("observed_at"),
                    "fields":dict(snap.get("fields",{})),"gateway":"isolated_fake"}})
        if action=="ac_control":
            mode=payload["mode"]
            app.step(app.peer.t,manual={mode:payload["enabled"]})
            return f"Existing AC {mode} preference updated through Runtime.step"
        if action=="ac_weather_refresh":
            app.d.pop("weather_slot",None);app.wake({})
            return "Existing runtime weather and AC schedule refresh requested"
        if action=="ac_manual_override":
            until=app.temporary_ac_override(payload["mode"],payload["enabled"])
            return "Temporary AC forecast override updated; expires at daily reset" if until else "Temporary AC forecast override cleared"
        if action=="manual_dispatch":
            until=app.manual_dispatch(payload["mode"])
            return "Manual native profile selected; 10-minute expiry" if until else "Manual native profile cleared"
        if action=="ev_plan_stage":
            self._require_ev_stage_token(payload.get("stage_token"))
            draft=self._stage_ev(payload)
            draft_token=secrets.token_urlsafe(32)
            self._rotate_ev_stage_token()
            self.ev_draft={**draft,"draft_token":draft_token}
            return ActionReply(200,{"accepted":True,"completed":True,"status":"ev_staged",
                "message":"EV forecast staged; charger is not controlled.",
                "draft_token":draft_token,"draft":{"method":draft["method"],
                "start":draft["start"],"end":draft["end"],
                "expected_energy_kwh":draft["expected_energy_kwh"]}})
        if action=="ev_plan_commit":
            self._require_ev_draft_token(payload.get("draft_token"))
            d=dict(self.ev_draft)
            app.plan(d["start"],d["end"])
            app.d["plan_intent"]={k:v for k,v in d.items() if k!="draft_token"}
            app.local.save();self.ev_draft=None;self._rotate_ev_stage_token()
            c.precomputed_vo=None;app.preview_key=None;self._last_completed_vo_display=None
            return "V5-calibrated EV forecast committed to the app; no charger command"
        if action=="ev_plan_cancel":
            self._require_ev_stage_token(payload.get("stage_token"))
            app.plan();app.d.pop("plan_intent",None);app.local.save();self.ev_draft=None;self._rotate_ev_stage_token()
            c.precomputed_vo=None;app.preview_key=None;self._last_completed_vo_display=None
            return "EV forecast cancelled; no charger command"
        if action=="backup_glide":
            self._require_draft_token(payload["draft_token"])
            self.draft_policy=self._policy_with(self.draft_policy,glide=payload["enabled"],blocks=self._blocks_parse(payload["blocks"]))
            self._rotate_draft_token();self.last_settings_result="Reserve glide draft validated; not applied";return self.last_settings_result
        if action=="sell_cutoff":
            self._require_draft_token(payload["draft_token"])
            self.draft_policy=self._policy_with(self.draft_policy,cutoff=float(payload["soc"])/100.0)
            self._rotate_draft_token();self.last_settings_result="Sell cutoff draft validated; not applied";return self.last_settings_result
        if action=="settings_stage":
            self._require_draft_token(payload["draft_token"])
            key=payload["key"];v=payload["value"]
            if key=="reserve_blocks":self.draft_policy=self._policy_with(self.draft_policy,blocks=self._blocks_parse(v))
            elif key=="spike_threshold":self.draft_policy=self._policy_with(self.draft_policy,spike=float(v))
            elif key=="negative_import_threshold":self.draft_policy=self._policy_with(self.draft_policy,negative=float(v))
            elif key=="curtailment_threshold":self.draft_curtailment=_curtailment_value(v)
            elif key=="sell_cutoff":self.draft_policy=self._policy_with(self.draft_policy,cutoff=float(v)/100.0)
            elif key=="ac_cutoff_minutes":
                if type(v) not in (int,float) or not float(v).is_integer() or not 0<=float(v)<1440:raise ValueError("AC cutoff must be whole minutes from 0 to 1439")
                self.draft_settings=self._forecast_with(self.draft_settings,ac_cutoff_hour=int(v)//60,ac_cutoff_minute=int(v)%60)
            elif key=="ac_schedule_rules":self.draft_settings=self._forecast_with(self.draft_settings,ac_schedule_rules=self._rules_parse(v))
            elif key=="ev_schedule_rules":self.draft_settings=self._forecast_with(self.draft_settings,ev_schedule_rules=self._ev_schedule_parse(v))
            elif key in {"charger_a","ev_factor","kwh_per_soc"}:
                c=dict(self.draft_calibration);c[{"ev_factor":"factor"}.get(key,key)]=float(v)
                if not 1<=c["charger_a"]<=40 or not .9<=c["factor"]<=1 or not .1<=c["kwh_per_soc"]<=5:raise ValueError("EV calibration is outside its V5 range")
                self.draft_calibration=c
            else:raise ValueError("unsupported setting")
            self._rotate_draft_token();self.last_settings_result=f"{key} draft validated; not applied";return self.last_settings_result
        if action=="pv_model":
            self._require_draft_token(payload["draft_token"])
            self.draft_settings=self._forecast_with(self.draft_settings,pv_shading_enabled=payload["shading"],pv_adaptive_enabled=payload["adaptive"])
            self._rotate_draft_token();self.last_settings_result="PV model draft validated; not applied";return self.last_settings_result
        if action=="settings_restore":
            self._require_draft_token(payload["draft_token"])
            self.draft_policy=self.source.policy;self.draft_settings=self.source.settings;self.draft_calibration=dict(self.active_calibration)
            self.draft_curtailment=self.active_curtailment
            self._rotate_draft_token();self.last_settings_result="Draft restored from persisted active app settings";return self.last_settings_result
        if action=="settings_apply":
            self._require_draft_token(payload["draft_token"])
            # A verified armed profile normally owns a dirty journal. The draft
            # token and serialized app.guard protect the settings transaction.
            if c.safety_pending or app.pending or (not c.armed and c.j.dirty()):
                raise ValueError("Resolve the pending SAFE release before applying settings")
            cal=dict(self.draft_calibration)
            p=self._policy_with(self.draft_policy)
            f=self._forecast_with(self.draft_settings,ev_schedule_kw=self._calibrated_kw(cal))
            curtailment=_curtailment_value(self.draft_curtailment)
            curtailment_changed=curtailment!=self.active_curtailment
            dispatch_settings=self._dispatch_with_curtailment(curtailment)
            payload_json=self._settings_json(p,f,cal,curtailment)
            try:
                with self.db:
                    cur=self.db.execute("UPDATE app_settings SET revision=revision+1,payload=?,updated_at=? WHERE id=1 AND revision=?",(payload_json,app.peer.t,self.settings_revision))
                    if cur.rowcount!=1:raise DraftConflict("Active settings changed during apply; refresh state")
                self.source.policy,self.source.settings=p,f
                self.active_calibration=cal
                self.active_curtailment=curtailment
                if curtailment_changed:
                    self._install_curtailment(dispatch_settings)
                    # Retain the old authorization record for the independent
                    # heartbeat's threshold mismatch check; it is not a new
                    # authorization. Keep operator ARM and invalidate the former
                    # current-price economic evidence until a fresh pass.
                    old_timing=c.timing.pop("va_resolve",None)
                    if (old_timing and old_timing.get("status")=="vova_complete"
                            and old_timing.get("read_only") is not True
                            and c.last_decision_record is not None):
                        self._last_completed_va=(deepcopy(c.last_decision_record),deepcopy(old_timing))
                    c.timing.pop("vo_precompute",None)
                    c.preview_decision_record=None
                    app.preview={"status":"unavailable","reason":"Curtailment threshold changed; waiting for fresh calculation","read_only":True}
                    app.timing["advisory_published"]=None
                    # If armed, a critical HB check independently verifies the
                    # old profile/authorization; a valid market authority
                    # change can transition to SAFE without operator DISARM.
                    # In completed DISARM request_check remains inactive.
                    c.precomputed_vo=None
                    app.preview_key=None
                    self._last_completed_vo_display=None
                    app.next=min(app.next,app.peer.t)
                    app.safety_heartbeat.request_check()
                app.local.l.update(cal);app.local.save()
            except Exception:
                app.errors['settings']='apply, rollback, or persistence failed'
                raise
            app.errors.pop('settings',None)
            self.settings_revision+=1
            self._rotate_draft_token()
            self.draft_policy=p;self.draft_settings=f;self.draft_calibration=dict(cal)
            self.draft_curtailment=curtailment
            # Settings are now durable; do not replay an obsolete precompute.
            # The normal serial runtime pass re-evaluates existing live authority.
            c.precomputed_vo=None
            app.preview_key=None
            self._last_completed_vo_display=None
            app.next=min(app.next,app.peer.t)
            self.last_settings_result="Validated settings applied"
            return self.last_settings_result
        raise PermissionError("unsupported app action")

    def dispatch(self,action,payload):
        if not getattr(self.app,"control_enabled",False):raise PermissionError("observe-only mode")
        if action not in self.ACTIONS:raise PermissionError("unsupported app action")
        try:
            with self.app.guard:
                self.app.check_owner()
                if self.app.dispatching: raise RuntimeError("dispatch in progress")
                message=self._dispatch(action,payload)
                if action in {"settings_stage","settings_apply","settings_restore","backup_glide","sell_cutoff","pv_model"}:
                    message=ActionReply(202,{"accepted":True,"message":message,"settings_draft_token":self.draft_token,"settings_revision":self.settings_revision})
        except ActionPending as e:
            self._audit(action,payload,"pending",str(e));raise
        except Exception as e:
            self._audit(action,payload,"rejected",type(e).__name__+": "+str(e))
            raise
        if isinstance(message,ActionReply):
            self._audit(action,payload,"accepted",str(message.body.get("message","completed")))
        else:self._audit(action,payload,"accepted",message)
        return message

    def capabilities(self):
        if not getattr(self.app,"control_enabled",False): return []
        actions=sorted(self.ACTIONS)
        from runtime_types import Fake
        if not self.controller.armed or not isinstance(self.controller.dev,Fake):actions.remove("sim_step")
        return actions

    def _decision_fields(self,record):
        if not record:return {"quantities":{},"va":{"action":"Unavailable"}}
        # Current executor records are captured from engine.Decision. Keep the
        # older compact record shape supported for data written by prior builds.
        if isinstance(record.get("decision"),dict):
            decision=record["decision"] or {}
            intent=decision.get("intent")
            intent=getattr(intent,"value",intent)
            deadlines=record.get("deadlines",{}) or {}
            quantities={}
            for key,label in (("Q1","q1_kwh"),("Q2","q2_kwh"),("Q3","q3_kwh"),("Q4","q4_kwh")):
                quantities[key]={"kwh":record.get(label),"unit":"kWh","tranches":[],
                                 "deadline":deadlines.get(key.lower())}
            quantities["Q4"].update(status=record.get("q4_status","available"),
                                    reason=record.get("q4_reason"))
            quantities["Q1"]["first_deficit"]=record.get("q1_first_deficit")
            quantities["Q1"]["obligations"]=record.get("q1_obligations",[])
            return {"quantities":quantities,"va":{"action":intent or "Wait / unavailable",
                "reason":decision.get("explanation"),"reason_code":decision.get("reason_code"),
                "quantity_kwh":decision.get("quantity_kwh"),"deadline":decision.get("deadline"),
                "hedge_summary":decision.get("replacement_cost_method"),
                "waiting_comparison":decision.get("wait_value"),"detail":decision}}
        engines=record.get("decision_engines",{}) or {}
        vo=engines.get("vo",{}) if isinstance(engines,dict) else {}
        va=engines.get("va",{}) if isinstance(engines,dict) else {}
        def q(key,total,unit):
            return {"kwh":vo.get(total),"unit":unit,"tranches":vo.get(key,[])}
        quantities={
            "Q1":q("q1_tranches","q1_required_ac_kwh","AC"),
            "Q2":q("q2_tranches","q2_stored_removable_kwh","stored"),
            "Q3":q("q3_tranches","q3_net_pv_surplus_kwh","AC"),
            "Q4":q("q4_tranches","q4_replenishable_stored_kwh","stored")}
        comp=record.get("comparison",{}) or {}
        nxt=record.get("next_slot",{}) or {}
        return {"quantities":quantities,"va":{"action":record.get("action") or "Wait / unavailable",
            "reason":record.get("reason"),"reason_code":record.get("reason_code"),
            "quantity_kwh":nxt.get("active_sell_quantity_ac_kwh"),
            "hedge_summary":va.get("hedge_method"),"waiting_comparison":comp,
            "detail":va}}

    def _notifications(self,metadata):
        intents=[]
        if metadata.get("ev_notify_plan_expired"):intents.append({"kind":"ev_plan_expired","at":metadata.get("physical_horizon_end")})
        for e in self.app.d.get("events",[])[-12:]:
            if e.get("kind") in {"start","stop","beyond_plan"}:
                intents.append({"kind":"ev_"+e["kind"],"at":e.get("at"),"expected_energy_kwh":e.get("kwh")})
        unique=[];seen=set()
        for x in intents:
            key=(x.get("kind"),x.get("at"))
            if key not in seen:seen.add(key);unique.append(x)
        return unique[-12:]

    def _current_preview(self,now):
        preview=dict(getattr(self.app,"preview",{"status":"unavailable","reason":"Preview not initialized","read_only":True}))
        if preview.get("status") in ("available","physical_only"):
            try:valid_until=float(preview.get("valid_until"))
            except (TypeError,ValueError,OverflowError):valid_until=0.0
            if not isfinite(valid_until) or valid_until<=now:
                return {"status":"unavailable","reason":"Preview expired; waiting for a fresh observation","read_only":True}
            preview['valid_until_local']=datetime.fromtimestamp(valid_until,self.zone).isoformat()
        return preview

    def state(self):
        app=self.app;c=self.controller
        # Take the completed decision and resolver timing from one controller
        # generation. Separate getter calls can otherwise pair an older
        # decision with the newer slot's in-flight timing (or vice versa).
        with c.lock:
            decision=deepcopy(c.last_decision_record)
            va_timing=deepcopy(c.timing.get("va_resolve") or {})
            readback={"observed_at":c._readback_at,"fields":deepcopy(c._readback_values),
                "armed":c.armed,"dirty":c.j.dirty()}
            execution_auth=c.authorization
            execution_target=c.last_intended_target
            execution_pending=c.safety_pending
            execution_armed=c.armed
            execution_reason=c.reason
            manual_authority=deepcopy(c.manual_authority)
            precomputed_vo=deepcopy(c.precomputed_vo)
        if (isinstance(decision,dict) and va_timing.get("status")=="vova_complete" and
                va_timing.get("read_only") is not True and
                va_timing.get("slot_start")):
            self._last_completed_va=(decision,va_timing)
        now=float(app.peer.t)
        if precomputed_vo:
            try:
                slot=int(precomputed_vo['slot']);issued=float(precomputed_vo['at'])
                expected_dispatch=c.dispatch if c.dispatch is not None else getattr(app,'preview_dispatch',None)
                if (precomputed_vo.get('dispatch')==expected_dispatch and expected_dispatch is not None and
                        isinstance(precomputed_vo.get('snapshot'),dict) and
                        hasattr(precomputed_vo.get('plan'),'flows') and
                        0<=now-issued<=360 and slot in (int(now//300)*300-300,int(now//300)*300,int(now//300)*300+300)):
                    self._last_completed_vo_display=(slot,issued,deepcopy(precomputed_vo['snapshot']),
                                                     deepcopy(precomputed_vo['plan']))
            except (KeyError,TypeError,ValueError,OverflowError):pass
        display_vo=self._last_completed_vo_display
        if display_vo and (now-display_vo[1]>360 or display_vo[0] not in (int(now//300)*300-300,int(now//300)*300,int(now//300)*300+300)):
            display_vo=None
        with app.guard:
            app.check_owner()
            p=self.source.observe()
            telemetry=self.source.telemetry_status()
            try:
                snap=self.source.snapshot(int(now//300)*300)
                if snap is None and hasattr(self.source,'physical_snapshot'):
                    snap=self.source.physical_snapshot(int(now//300)*300)
            except Exception:snap=None
            i=self.source.inputs;policy=self.source.policy;settings=self.source.settings
            cache=dict(self.source.cache)
            # Pair the current model state with the same snapshot generation,
            # not the deliberately frozen Vo timeline from another cycle.
            current_pv_state=deepcopy(app.local.l.get('shaded' if settings.pv_shading_enabled else 'raw'))
            armed=c.armed;reason=c.reason;dirty=c.j.dirty()
        timeline_snap=(display_vo[2] if display_vo else snap)
        meta=(timeline_snap or {}).get("forecast_metadata",{})
        current_model_meta=(snap or {}).get("forecast_metadata",{})
        timeline=[];prices=meta.get("amber_intervals",[])
        # Keep raw Solcast and the provider's already-adjusted PV on one exact
        # native time grid. This is display-only: no forecast is re-derived for
        # the engine, and missing raw points remain gaps instead of zeroes.
        raw_points=sorted((float(a),float(v)) for a,v in app.source.inputs.raw_pv_points
                          if isinstance(a,(int,float)) and isinstance(v,(int,float))
                          and isfinite(float(a)) and isfinite(float(v)) and float(v)>=0)
        def raw_pv_at(t):
            if not raw_points:return None
            if t<raw_points[0][0] or t>raw_points[-1][0]:return None
            if t==raw_points[0][0]:return raw_points[0][1]
            if t==raw_points[-1][0]:return raw_points[-1][1]
            for (a,x),(b,y) in zip(raw_points,raw_points[1:]):
                if a<=t<=b:return x+(y-x)*(t-a)/(b-a)
            return None
        flow_by_epoch={}
        chart_dispatch=c.dispatch if c.dispatch is not None else getattr(app,"preview_dispatch",None)
        current_slot=int(now//300)*300
        try:
            if display_vo and chart_dispatch is not None:
                cached_slots=display_vo[2]["slots"]
                cached_plan=display_vo[3]
                if len(cached_slots)==len(cached_plan.flows):
                    flow_by_epoch={datetime.fromisoformat(row["start"]).timestamp():(row,flow)
                        for row,flow in zip(cached_slots,cached_plan.flows)}
        except (KeyError,TypeError,ValueError,OverflowError):
            flow_by_epoch={}
        current_va_grid=None
        current_va_slot=None
        try:
            raw_decision=(decision or {}).get('decision') or {}
            candidate_grid=raw_decision.get('grid_kw')
            completed_slot=stamp(va_timing.get('slot_start')) if va_timing.get('slot_start') else None
            if (isinstance(candidate_grid,(int,float)) and isfinite(float(candidate_grid)) and
                    app.arm_requested and p.signal.confirmed is True and not p.signal.fault and
                    completed_slot==int(p.signal.slot)==current_slot and
                    va_timing.get('status')=='vova_complete' and va_timing.get('read_only') is not True):
                current_va_grid=float(candidate_grid);current_va_slot=current_slot
        except (TypeError,ValueError,OverflowError):pass
        for slot in (timeline_snap or {}).get("slots",[]):
            t=datetime.fromisoformat(slot["start"]).timestamp()
            price=next((x for x in prices if datetime.fromisoformat(x["start"]).timestamp()<=t<datetime.fromisoformat(x["end"]).timestamp()),None)
            end_epoch=t+float(slot.get("duration_hours",0))*3600
            ess_kw=soc_end=None
            physical=flow_by_epoch.get(t)
            if physical:
                row,flow=physical;hours=float(row.get("duration_hours",0))
                if hours>0:
                    ess_kw=(flow.ess_to_load_kwh+flow.ess_to_export_kwh-
                            flow.pv_to_ess_kwh-flow.grid_to_ess_kwh)/hours
                    grid_kw=(flow.grid_to_load_kwh+flow.grid_to_ess_kwh-flow.grid_export_kwh)/hours
                    capacity=getattr(chart_dispatch,"capacity_kwh",None)
                    if capacity and capacity>0:soc_end=100.0*flow.soc_end_kwh/capacity
                else:grid_kw=None
            else:grid_kw=None
            va_grid=current_va_grid if t==current_va_slot else None
            timeline.append({"start_epoch":t,"end_epoch":end_epoch,
                "start_local":datetime.fromtimestamp(t,self.zone).isoformat(),
                "end_local":datetime.fromtimestamp(end_epoch,self.zone).isoformat(),
                "duration_hours":slot.get("duration_hours"),"raw_pv_kw":raw_pv_at(t),
                "pv_kw":slot["pv_dc_kw"],"load_kw":slot["load_ac_kw"],
                "ess_kw":ess_kw,"grid_kw":grid_kw,"va_grid_kw":va_grid,"soc_percent":soc_end,"ess_soc_basis":"Vo physical baseline projection" if physical else None,
                "vo_projection_at":datetime.fromtimestamp(display_vo[1],self.zone).isoformat() if display_vo else None,
                "vo_projection_age_seconds":max(0.0,now-display_vo[1]) if display_vo else None,
                "import_aud_kwh":price.get("import_aud_kwh") if price else None,
                "export_aud_kwh":price.get("export_aud_kwh") if price else None})
        history_rows={"pv":[],"load":[],"ess":[],"grid":[],"soc":[],"prices":[]}
        try:
            found=self.db.execute("SELECT role,source_at,value FROM chart_samples WHERE source_at>=? AND source_at<=? ORDER BY source_at,role",(now-6*3600,now)).fetchall()
            for role,source_at,value in found:
                at=float(source_at);value=float(value)
                if role=="pv":history_rows["pv"].append({"at_epoch":at,"pv_kw":value/1000.0})
                elif role=="load":history_rows["load"].append({"at_epoch":at,"load_kw":value/1000.0})
                elif role=="battery_power":history_rows["ess"].append({"at_epoch":at,"ess_kw":-value/1000.0})
                elif role=="grid_power":history_rows["grid"].append({"at_epoch":at,"start_epoch":at-30.0,"end_epoch":at+30.0,"grid_kw":value/1000.0})
                elif role=="soc":history_rows["soc"].append({"at_epoch":at,"soc_percent":value})
            # Chart-only reconstruction of a held PV zero from existing
            # native observation rows. Require valid zero observations in all
            # four quarter-minute buckets and reject any missing/invalid or
            # nonzero observation in the minute. No extra recorder writes;
            # no older source/transport gap is invented as zero.
            try:
                pv_buckets={int(x['at_epoch']//60)*60 for x in history_rows['pv']}
                bounds=(int((now-6*3600+59)//60)*60,int(now//60)*60)
                held=self.db.execute("SELECT CAST(t.t/60 AS INTEGER)*60 AS bucket FROM telemetry t JOIN telemetry_quality q ON q.t=t.t "
                    "WHERE t.t>=? AND t.t<? GROUP BY bucket HAVING COUNT(DISTINCT CAST(t.t/15 AS INTEGER))=4 "
                    "AND SUM(CASE WHEN q.pv=1 AND t.pv=0.0 THEN 1 ELSE 0 END)=COUNT(*) ORDER BY bucket",bounds).fetchall()
                for (bucket,) in held:
                    if bucket not in pv_buckets:history_rows['pv'].append({'at_epoch':float(bucket+30),'pv_kw':0.0,'basis':'held_ha_state'})
                history_rows['pv'].sort(key=lambda x:x['at_epoch'])
            except (sqlite3.Error,KeyError,TypeError,ValueError,OverflowError):pass
            try:
                price_rows=self.db.execute("SELECT start_at,end_at,buy,fit,source_at FROM chart_prices WHERE start_at>=? AND start_at<=? ORDER BY start_at",(now-6*3600,now)).fetchall()
                history_rows["prices"]=[{"start_epoch":float(a),"end_epoch":float(b),"import_aud_kwh":float(buy),"export_aud_kwh":float(fit),"source_at":float(src)} for a,b,buy,fit,src in price_rows]
            except Exception:
                history_rows["prices"]=[]
        except Exception:
            # Older app data stores may predate chart_samples. No history is
            # fabricated and forecast display remains available.
            history_rows={"pv":[],"load":[],"ess":[],"grid":[],"soc":[],"prices":[]}
        def local_ts(t):
            return datetime.fromtimestamp(float(t),self.zone).isoformat() if t else None
        control_enabled=getattr(app,"control_enabled",False)
        observer_disarmed=bool(control_enabled and not app.arm_requested)
        # A same-slot executor record remains useful historical evidence, not
        # the current Vo/Va calculation after explicit DISARM. The observer
        # record or lack of one owns current quantities and decisions.
        if observer_disarmed:
            decision=None
        d=self._decision_fields(decision)
        preview=self._current_preview(now)
        if not decision and preview.get("status")=="available" and preview.get("kind")!="exception":
            v=preview.get("vo_va",{}) or {}
            d={"quantities":{k:{"kwh":v.get(k.lower()+"_kwh"),"unit":"preview","tranches":[]}
                              for k in ("Q1","Q2","Q3","Q4")},
               "va":{"action":"Read-only preview: "+str((v.get("decision") or {}).get("intent","unknown")),
                    "reason":"preview only; no command was authorized", "quantity_kwh":(v.get("decision") or {}).get("quantity_kwh"),
                    "price_summary":"Current confirmed pair and covered Amber horizon",
                    "hedge_summary":"Preview only", "waiting_comparison":"Preview only"}}
        local=app.local.l
        selected_pv_key='shaded' if settings.pv_shading_enabled else 'raw'
        pv_state=current_pv_state
        if not isinstance(pv_state,dict):pv_state={}
        def state_number(key):
            v=pv_state.get(key)
            return float(v) if type(v) in (int,float) and isfinite(float(v)) else None
        def state_time(key):
            v=state_number(key)
            return local_ts(v) if v is not None and v>0 else None
        adaptive_state={"selected_model":selected_pv_key,"present":bool(pv_state),
            "source_issue_at":state_time('p'),"state_at":state_time('t'),
            "generated_at":state_time('g'),"last_accepted_bin_at":state_time('l'),
            "correction_percent":(state_number('m')*100 if state_number('m') is not None else None),
            "persistence_minutes":state_number('h'),"shade_enabled":pv_state.get('q')==1,
            "adaptive_enabled":pv_state.get('u')==1,"sample_power_w":state_number('aW'),
            "source_reason":pv_state.get('why') if isinstance(pv_state.get('why'),str) else None,
            "qualification":(current_model_meta.get('pv_adjustment') or {}).get('adaptive_qualification')}
        saved_method=str(local.get("ev_plan_method","SOC"))
        form_method=saved_method if saved_method in {"SOC","Duration"} else "SOC"
        saved_start=str(local.get("ev_plan_start_time", ""))
        # New one-off drafts always start at the next valid quarter-hour; the
        # prior preference remains visible only in saved_plan_preferences below.
        start_options,start_default=ev_start_options(now,self.zone)
        intent=app.d.get("plan_intent",{})
        ev_start=i.ev_plan_start if i.ev_plan_committed else intent.get("start")
        ev_end=i.ev_plan_end if i.ev_plan_committed else intent.get("end")
        ev_kw=i.ev_plan_kw if i.ev_plan_committed else intent.get("charger_kw")
        ev_energy=intent.get("expected_energy_kwh")
        ev={"session_state":"Session active (metered)" if app.local.ev.active else "Power measured" if i.ev_active else "No active session",
            "stage_token":self.ev_stage_token,
            "plan_status":"Committed" if i.ev_plan_committed else "Expired" if intent and ev_end and ev_end<=now else "No active plan",
            "plan_window":f"{local_ts(ev_start)} → {local_ts(ev_end)}" if ev_start and ev_end else None,
            "expires_at":local_ts(i.ev_plan_expires_at) if i.ev_plan_expires_at else local_ts(ev_end),
            "expected_energy_kwh":ev_energy,"charger_kw":ev_kw,"method":intent.get("method"),
            "start_soc":intent.get("start_soc"),"target_soc":intent.get("target_soc"),
            "duration_hours":intent.get("duration_hours"),
            "session_energy_kwh":app.d.get("energy"),"measured_power_kw":i.ev_power_kw,
            "saved_plan_preferences":{"method":saved_method,"start_time":saved_start,
                "target_soc":local.get("ev_target_soc"),"start_soc":local.get("ev_start_soc"),
                "duration_hours":local.get("ev_duration_hours"),
                "energy_per_soc_kwh":local.get("ev_energy_per_soc_kwh")},
            "elevated_load_event":{"active":bool(local.get("elevated_event",{}).get("a",0)),
                "observed_extra_kwh":float(local.get("elevated_event",{}).get("e",0))/1000,
                "quiet_buckets":int(local.get("elevated_event",{}).get("q",0))},
            "detection_candidate":False,"notification_intents":self._notifications(meta),
            "notification_state":"Intents displayed only; not sent"}
        ac_windows=[{"start":local_ts(a),"end":local_ts(b),"kw":kw,"mode":mode} for a,b,kw,mode in i.ac_intervals]
        ac={"status":"Weather blocked" if app.errors.get("sample") else "Forecast / schedule","heating":i.ac_heating_expected,"cooling":i.ac_cooling_expected,
            "sustain":bool(app.d.get("sustain",False)),"phase":i.ac_observed_phase,
            "cutoff_local":f"{settings.ac_cutoff_hour:02d}:{settings.ac_cutoff_minute:02d}",
            "cutoff_minutes":settings.ac_cutoff_hour*60+settings.ac_cutoff_minute,
            "schedule_windows":ac_windows,"manual_heat":local.get("manual_heat",False),
            "manual_cool":local.get("manual_cool",False),"weather_errors":app.errors.get("sample")}
        qdetails=d["quantities"]
        prior_record,prior_timing=(self._last_completed_va or (None,None))
        assessment=va_status_projection(decision,va_timing,
                                        p.signal,preview,now,self.zone,
                                        previous_record=prior_record,
                                        previous_timing=prior_timing)
        if observer_disarmed:
            kind=preview.get("status","unavailable")
            label=(d.get("va",{}).get("action","Read-only advisory preview") if kind=="available" else
                   "Physical Vo ready · waiting for confirmed Amber" if kind=="physical_only" else
                   "Disarmed · current advisory unavailable")
            previous=None
            if isinstance(prior_record,dict):
                old=self._decision_fields(prior_record).get("va",{})
                previous={"action":old.get("action"),"reason":old.get("reason"),
                    "slot_start":(prior_timing or {}).get("slot_start"),"evaluated_at":(prior_timing or {}).get("completed_at"),"status":"historical"}
            assessment={"status":"preview_only" if kind=="available" else "pending_price" if kind=="physical_only" else "missing_data",
                "current":False,"label":label,"action":None,"reason":preview.get("reason"),
                "slot_start":None,"slot_end":None,"evaluated_at":None,"previous":previous,
                "source":"read_only_preview" if kind in ("available","physical_only") else "none"}
        if preview.get("kind")=="vo_only" and assessment.get("status")!="evaluated":
            v=preview.get("vo_va",{}) or {};deadlines=v.get("deadlines",{}) or {}
            qdetails={f"Q{n}":{"kwh":v.get(f"q{n}_kwh"),"unit":"physical","tranches":[],
                              "deadline":deadlines.get(f"q{n}")}
                      for n in range(1,5)}
            qdetails["Q1"]["first_deficit"]=v.get("q1_first_deficit")
            qdetails["Q1"]["obligations"]=v.get("q1_obligations",[])
            d={**d,"va":{"action":"Waiting for confirmed Amber pair",
                "reason":preview.get("reason"),"quantity_kwh":None,
                "price_summary":"No current confirmed pair","hedge_summary":"Not evaluated",
                "waiting_comparison":"Unavailable until pricing is confirmed"}}
        active=self._blocks_ui(policy.blocks)
        active_rules=self._rules_ui(settings.ac_schedule_rules)
        active_schedule_summary="; ".join("/".join(x["days"])+" "+x["start_local"]+"–"+x["end_local"]+" "+x["mode"] for x in active_rules) or "No configured forecast periods"
        fields=[
            {"key":"spike_threshold","label":"Exceptional export threshold (AUD/kWh)","value":self.draft_policy.spike,"type":"number","enabled":True},
            {"key":"negative_import_threshold","label":"Negative import threshold (AUD/kWh)","value":self.draft_policy.negative,"type":"number","enabled":True},
            {"key":"curtailment_threshold","label":"Curtailment threshold (AUD/kWh)","value":self.draft_curtailment,"type":"number","enabled":True},
            {"key":"ev_schedule_rules","label":"Weekly EV forecast","value":self._ev_schedule_ui(self.draft_settings.ev_schedule_rules),"type":"weekly_ev_schedule","enabled":True},
        ]
        ev_fields=[
            {"key":"charger_a","label":"EV charger current (A)","value":self.draft_calibration["charger_a"],"type":"number","enabled":True},
            {"key":"ev_factor","label":"EV power calibration factor","value":self.draft_calibration["factor"],"type":"number","enabled":True},
            {"key":"kwh_per_soc","label":"EV energy per 1% EV SoC (kWh)","value":self.draft_calibration["kwh_per_soc"],"type":"number","enabled":True}]
        ac_fields=[
            {"key":"ac_cutoff_minutes","label":"Morning AC switch-off","value":f"{self.draft_settings.ac_cutoff_hour:02d}:{self.draft_settings.ac_cutoff_minute:02d}","type":"time","enabled":True},
            {"key":"ac_schedule_rules","label":"AC schedule rules (JSON)","value":json.dumps(self._rules_ui(self.draft_settings.ac_schedule_rules),separators=(",",":")),"type":"text","enabled":True}]
        try:grid_power_obs=app.peer.grid_power_observation()
        except (AttributeError,KeyError,TypeError,ValueError,OverflowError):
            grid_power_obs={"value_w":None,"age_seconds":None,"status":"unavailable","source_time":None}
        vals={}
        for name,unit in (("pv","W"),("load","W")):
            item=telemetry[name]
            vals[name]=(item["value"]/1000 if item["value"] is not None else None)
        decision_details=self._decision_fields(decision)
        decision_label=decision_details.get("va",{}).get("action") if decision else "Unavailable"
        decision_reason=decision_details.get("va",{}).get("reason") if decision else None
        decision_slot=None if observer_disarmed else va_timing.get("slot_start")
        decision_for_market=bool(assessment.get("status")=="evaluated" and assessment.get("current"))
        audit_count=self.db.execute("SELECT COUNT(*) FROM app_action_audit").fetchone()[0]
        audit_rows=self.db.execute("SELECT at,action,result,message FROM app_action_audit ORDER BY seq DESC LIMIT 8").fetchall()
        audit=[{"at":local_ts(a),"action":b,"result":c,"message":d} for a,b,c,d in reversed(audit_rows)]
        control_enabled=getattr(app,"control_enabled",False)
        reserve_transition=None
        if policy.glide:
            from datetime import time as local_time, timedelta
            current_local=datetime.fromtimestamp(now,self.zone)
            candidates=[]
            for day_offset in (0,1,2):
                local_date=current_local.date()+timedelta(days=day_offset)
                for minute,reserve_soc in policy.blocks:
                    candidate=datetime.combine(local_date,local_time(minute//60,minute%60)).replace(tzinfo=self.zone,fold=0)
                    if candidate.astimezone(__import__('datetime').timezone.utc).astimezone(self.zone).replace(tzinfo=None)!=candidate.replace(tzinfo=None):
                        continue
                    ts=candidate.timestamp()
                    if not now<ts<=now+24*3600:continue
                    before=policy.reserve(ts-1,self.zone,p.floor)
                    after=policy.reserve(ts+1,self.zone,p.floor)
                    if abs(after-before)>1e-9:candidates.append((ts,after))
            if candidates:
                ts,after=min(candidates)
                reserve_transition={"at":local_ts(ts),"reserve_percent":round(after*100),"basis":"active persisted reserve schedule"}
        # Active reserve schedule is a separate percentage overlay; it never
        # shares the power axis or reads from a staged/draft schedule.
        reserve_schedule=[]
        reserve_lo=now-6*3600;reserve_hi=now+24*3600
        try:
            reserve_schedule.append({"at_epoch":reserve_lo,
                "reserve_percent":round(policy.reserve(reserve_lo,self.zone,p.floor)*100,3),
                "at":local_ts(reserve_lo),"source":"active persisted schedule"})
            if policy.glide:
                from datetime import time as local_time, timedelta
                current_local=datetime.fromtimestamp(now,self.zone)
                for day_offset in (-1,0,1,2):
                    local_date=current_local.date()+timedelta(days=day_offset)
                    for minute,_ in policy.blocks:
                        candidate=datetime.combine(local_date,local_time(minute//60,minute%60)).replace(tzinfo=self.zone,fold=0)
                        if candidate.astimezone(__import__('datetime').timezone.utc).astimezone(self.zone).replace(tzinfo=None)!=candidate.replace(tzinfo=None):continue
                        ts=candidate.timestamp()
                        if reserve_lo<ts<reserve_hi:
                            reserve_schedule.append({"at_epoch":ts,
                                "reserve_percent":round(policy.reserve(ts+1,self.zone,p.floor)*100,3),
                                "at":local_ts(ts),"source":"active persisted schedule"})
            reserve_schedule.append({"at_epoch":reserve_hi,
                "reserve_percent":round(policy.reserve(reserve_hi,self.zone,p.floor)*100,3),
                "at":local_ts(reserve_hi),"source":"active persisted schedule"})
            reserve_schedule.sort(key=lambda x:x["at_epoch"])
        except (TypeError,ValueError,OverflowError):reserve_schedule=[]
        profile_days=int(getattr(i,"load_profile_complete_days",0) or 0)
        profile_is_dated=bool(app.local.l.get('profile_as_of'))
        slot_count=len((snap or {}).get('slots',[]))
        pv_adjustment=current_model_meta.get('pv_adjustment') or {}
        if not snap or not slot_count:
            forecast_status="Unavailable"
            forecast_detail="No valid physical forecast snapshot is available; no values are inferred."
        elif profile_days<7 or not profile_is_dated:
            forecast_status="Available · load profile unqualified"
            forecast_detail=f"{slot_count} forecast intervals available. Validated seven-day load profile: {min(profile_days,7)}/7 days; learning may continue, and the plant-input gate is reported separately."
        elif pv_adjustment and not pv_adjustment.get('adaptive_qualified',False):
            forecast_status="Available · PV adjustor not qualified"
            forecast_detail=f"{slot_count} forecast intervals available. PV adjustment: {pv_adjustment.get('adaptive_qualification','qualification unavailable')}; raw forecast remains labelled."
        else:
            forecast_status="Forecast available"
            forecast_detail=f"{slot_count} forecast intervals available; load profile is dated and complete."
        plant_inputs_ready=bool(p.ready and p.remote and p.grid=='on' and p.healthy)
        plant_detail=(f"Grid {p.grid}; remote control {'available' if p.remote else 'unavailable'}; equipment {'healthy' if p.healthy else 'faulted or unknown'}; current SOC {'fresh' if p.ready else 'stale or unavailable'}."
                      if plant_inputs_ready else f"Grid {p.grid}; remote control {'available' if p.remote else 'unavailable'}; equipment {'healthy' if p.healthy else 'faulted or unknown'}; current SOC {'fresh' if p.ready else 'stale or unavailable'}. This plant-input state is separate from forecast training.")
        def public_error(v):
            if isinstance(v,dict):
                return " ".join(str(v[k]) for k in ("type","name","code","stage") if v.get(k) is not None)
            return str(v)
        error_detail="; ".join(f"{k}: {public_error(v)}" for k,v in app.errors.items())
        with app.guard:
            stored_count,stored_last=self.db.execute("SELECT COUNT(*),MAX(t) FROM telemetry").fetchone()
            stored_quality=self.db.execute("SELECT home,ac,pv,soc,ev FROM telemetry_quality ORDER BY t DESC LIMIT 1").fetchone()
            profile_window=local_ts(app.local.l.get('profile_window_end',0))
            profile_as_of=local_ts(app.local.l.get('profile_as_of',0))
            profile_receipt=app.local.l.get('profile_seed_receipt')
        if not control_enabled:
            readback={"observed_at":None,"fields":{},"armed":False,"dirty":dirty}
        if not control_enabled:
            execution={"stage":"observe_only","label":"Observe-only · no device command",
                "profile":None,"readback":"No actuator path or device readback is available in observe-only mode."}
        elif execution_pending:
            execution={"stage":"safe_pending","label":"SAFE release pending",
                "profile":None,"readback":"Executor is waiting for verified SAFE readback.",
                "matches_cached_readback":False}
        elif not execution_armed:
            safe_verified=(execution_target is not None and execution_target.mode=="self" and
                execution_target.export==0.0 and self._safe_fields(readback.get("fields",{})) and
                execution_reason=="SAFE_VERIFIED")
            if safe_verified:
                execution={"stage":"safe_verified","label":"SAFE verified · disarmed",
                    "profile":self._profile_dict(execution_target),
                    "readback":("Fresh SAFE transition readback matches the required profile." if app.arm_requested else "Historical final SAFE readback; no live readback is claimed after DISARM."),
                    "readback_at_monotonic":readback.get("observed_at"),
                    "matches_cached_readback":True}
            else:
                execution={"stage":"disarmed","label":"Disarmed",
                    "profile":None,"readback":"No economic command is authorized; device SAFE is not claimed.",
                    "readback_at_monotonic":readback.get("observed_at"),
                    "matches_cached_readback":False}
        elif manual_authority is not None and execution_target is not None:
            expected=self._profile_dict(execution_target)
            fields=readback.get("fields",{}) or {}
            try:matches=(fields.get("mode")==expected["mode"] and all(abs(float(fields[k])-float(expected[k]))<.1 for k in ("export","pcs","charge","discharge")))
            except (KeyError,TypeError,ValueError,OverflowError):matches=False
            execution={"stage":"authorized_profile","label":"Operator manual profile",
                "profile":expected,"manual":True,
                "readback":"Verified manual profile readback matches the selected profile." if matches else
                           "Manual profile readback does not match the selected profile.",
                "readback_at":local_ts(readback.get("observed_at")),"matches_cached_readback":matches}
        elif (execution_auth is not None and
              execution_auth.curtailment_threshold_aud_kwh!=self.active_curtailment):
            execution={"stage":"armed_waiting","label":"Armed · settings changed; waiting for verified command",
                "profile":None,"readback":"Previous profile used the old curtailment threshold; fresh authorization is required.",
                "matches_cached_readback":False}
        elif execution_auth is None or execution_target is None:
            execution={"stage":"armed_waiting","label":"Armed · waiting for verified command",
                "profile":None,"readback":"No active authorization record is available."}
        else:
            expected={"mode":execution_target.mode,"export":execution_target.export,
                      "pcs":execution_target.pcs,"charge":execution_target.charge,
                      "discharge":execution_target.discharge}
            readback_fields=readback.get("fields",{}) or {}
            try:
                matches=(all(k in readback_fields for k in expected) and readback_fields.get("mode")==expected["mode"] and
                         all(abs(float(readback_fields[k])-float(expected[k]))<.1 for k in ("export","pcs","charge","discharge")))
            except (TypeError,ValueError,OverflowError):matches=False
            execution={"stage":"authorized_profile","label":"Last authorized profile",
                "profile":expected,"command_id":execution_auth.command_id,
                "readback":"Last cached executor readback matches the authorized profile." if matches else
                           "Last cached executor readback does not match the authorized profile.",
                "readback_at":local_ts(readback.get("observed_at")),"matches_cached_readback":matches}
        if execution_pending:
            selected_intent={"source":"none","status":"safe_pending","intent":None,
                "reason":"SAFE release pending; final readback is unverified.",
                "current_for_market":False,"quantity_kwh":None,"quantities":{},"authorized":False,
                "execution_relation":"No economic intent is active while SAFE is pending."}
        elif not app.arm_requested and preview.get("status")=="available":
            v=preview.get("vo_va",{}) or {};chosen=(v.get("decision") or {}) if isinstance(v,dict) else {}
            intent=chosen.get("intent") if isinstance(chosen,dict) else None
            selected_intent={"source":"read_only_preview","status":"preview_only",
                "intent":getattr(intent,"value",intent),"reason":preview.get("reason"),
                "current_for_market":bool(p.signal.confirmed and not p.signal.fault),
                "quantity_kwh":chosen.get("quantity_kwh") if isinstance(chosen,dict) else None,
                "quantities":{k:{"kwh":v.get(k.lower()+"_kwh"),"unit":"preview","tranches":[]}
                    for k in ("Q1","Q2","Q3","Q4")},"authorized":False,
                "execution_relation":"Disarmed advisory preview; not an actuator selection."}
        elif decision:
            selected_intent={"source":"controller_record","status":"selected" if decision_for_market else "historical",
                "intent":decision_label,"reason":decision_reason,"current_for_market":decision_for_market,
                "quantity_kwh":decision_details.get("va",{}).get("quantity_kwh"),
                "quantities":decision_details.get("quantities",{}),
                "execution_relation":"Selection is separate from the executor profile and device readback."}
        elif preview.get("status")=="available":
            v=preview.get("vo_va",{}) or {};chosen=(v.get("decision") or {}) if isinstance(v,dict) else {}
            intent=chosen.get("intent") if isinstance(chosen,dict) else None
            selected_intent={"source":"read_only_preview","status":"preview_only",
                "intent":getattr(intent,"value",intent),"reason":preview.get("reason"),
                "current_for_market":bool(p.signal.confirmed),"quantity_kwh":chosen.get("quantity_kwh") if isinstance(chosen,dict) else None,
                "quantities":{k:{"kwh":v.get(k.lower()+"_kwh"),"unit":"preview","tranches":[]}
                    for k in ("Q1","Q2","Q3","Q4")},"authorized":False,
                "execution_relation":"Preview is not a device command or readback."}
        elif preview.get("status")=="physical_only":
            selected_intent={"source":"read_only_preview","status":"physical_only",
                "intent":None,"reason":"Physical Vo only; Va awaits confirmed Amber.",
                "current_for_market":False,"quantity_kwh":None,"quantities":d.get("quantities",{}),"authorized":False,
                "execution_relation":"Physical quantities are not a device command or readback."}
        else:
            selected_intent={"source":"none","status":"unavailable","intent":None,
                "reason":preview.get("reason") or "No current decision record.",
                "current_for_market":False,"quantity_kwh":None,"quantities":d.get("quantities",{}),"authorized":False,
                "execution_relation":"No selected intent or device execution is claimed."}
        if execution["stage"]=="safe_pending":
            next_action_title="SAFE pending · no economic intent is active"
            next_action_reason=execution_reason
        elif execution["stage"]=="safe_verified":
            next_action_title="SAFE verified · disarmed"
            next_action_reason=execution_reason
        elif execution["stage"]=="authorized_profile" and execution.get("matches_cached_readback"):
            next_action_title="Device profile verified: "+str((execution.get("profile") or {}).get("mode","unknown"))
            next_action_reason=execution_reason
        elif not control_enabled:
            next_action_title=("Read-only preview: "+str(selected_intent.get("intent"))
                if selected_intent.get("intent") else "No current read-only selection")
            next_action_reason=selected_intent.get("reason")
        else:
            next_action_title="No active verified economic command"
            next_action_reason=execution_reason
        release_state=("Observe only" if not control_enabled else
            "SAFE pending · device state unverified" if execution_pending else
            "SAFE verified · disarmed" if execution.get("stage")=="safe_verified" else
            "Profile active · cached readback matches" if execution.get("stage")=="authorized_profile" and execution.get("matches_cached_readback") else
            "Readback mismatch" if execution.get("stage")=="authorized_profile" else
            "Dirty" if dirty else "Disarmed · no SAFE claim")
        return self._json_safe({"app_name":getattr(app,"dashboard_name","TYN Power Controller"),"mode":"observe-only" if not control_enabled else "commissioning",
            "as_of":local_ts(now),"timing":{
                "confirmed_pair":dict(self.source.timing.get("confirmed_pair") or {}),
                "vo_precompute":dict(c.timing.get("vo_precompute") or {}),
                "va_resolve":dict(c.timing.get("va_resolve") or {}),
                "advisory_published":dict(app.timing.get("advisory_published") or {}),
                "execution_stage":"observe_only" if not control_enabled else execution["stage"],
                "dashboard_state_snapshot_at":local_ts(now)},"capabilities":self.capabilities(),
            "controller":{"state":"Armed" if armed else "Disarmed","executor_state":"Armed" if armed else "SAFE" if execution.get("stage")=="safe_verified" else "Waiting","operator_state":"ARM" if app.arm_requested else "DISARM","arm_requested":bool(app.arm_requested),"release_complete":bool(getattr(app,'release_complete',False)),"safety_pending":bool(execution_pending),"reason":reason,"runtime_owner":"native.Runtime","authority_note":"No command sent; device mode/readback is not available in observe-only mode." if not control_enabled else "Operator ARM intent is separate from current executor authority. Manual selection uses live physical guards and verified readback."},
            "battery":{"soc_percent":(telemetry["soc"]["value"] if telemetry["soc"]["value"] is not None else None),
                "capacity_kwh":getattr(c.dispatch,"capacity_kwh",None) if c.dispatch is not None else getattr(getattr(app,"preview_dispatch",None),"capacity_kwh",None),
                "reserve_percent":(telemetry["backup"]["value"] if telemetry["backup"]["value"] is not None else None),"glide_state":"Enabled" if policy.glide else "Disabled",
                "glide_detail":"Persisted native Policy","glide_payload":{"enabled":self.draft_policy.glide,"blocks":self._blocks_ui(self.draft_policy.blocks)}},
            "energy":{"pv_kw":vals["pv"],"load_kw":vals["load"],"pv_status":telemetry["pv"]["status"],"load_status":telemetry["load"]["status"],"pv_age_seconds":telemetry["pv"]["age_seconds"],"load_age_seconds":telemetry["load"]["age_seconds"]},
            "market":{"confirmed":bool(p.signal.confirmed and not p.signal.fault),"import_aud_kwh":p.signal.buy if p.signal.confirmed and not p.signal.fault else None,"export_aud_kwh":p.signal.fit if p.signal.confirmed and not p.signal.fault else None,"interval":f"{local_ts(p.signal.slot)} to {local_ts(p.signal.slot+p.signal.duration)}" if p.signal.confirmed and not p.signal.fault else None},
            "grid":{"state":{"On Grid":"On Grid","Off Grid (auto)":"Off Grid (auto)","Off Grid (manual)":"Off Grid (manual)"}.get(telemetry["grid"]["value"],"Unavailable"),
                "power_kw":(grid_power_obs.get("value_w")/1000.0 if grid_power_obs.get("value_w") is not None else None),
                "power_age_seconds":grid_power_obs.get("age_seconds"),"power_status":grid_power_obs.get("status"),
                "power_source_time":grid_power_obs.get("source_time"),
                "power_available":grid_power_obs.get("value_w") is not None,
                "detail":"Grid connection state and optional signed power: positive import, negative export."},
            "plant":{"state":"Inputs healthy / on-grid" if p.ready and p.remote and p.grid=='on' and p.healthy else ("Off grid" if p.grid=='off' else "Inputs blocked")},
            "execution":execution,"selected_intent":selected_intent,"va_assessment":assessment,
            "reserve_schedule":reserve_schedule,
            "next_action":{"title":next_action_title,"reason":next_action_reason,
                "current_for_market":decision_for_market,
                "preview_valid_until":preview.get("valid_until_local") if preview.get("status") in ("available","physical_only") else None,"reserve_transition":reserve_transition},
            "decision":{"action":(decision_label+" · observe-only record") if decision_label and decision_for_market and not control_enabled else
                    decision_label if decision_for_market else assessment.get("label") or "No current Va evaluation",
                "explanation":((assessment.get("reason") or decision_reason or "Decision recorded")+" · no device command was sent") if not control_enabled and decision_for_market else
                    assessment.get("reason") or decision_reason if decision or assessment.get("status") not in ("unresolved","previous") else "No controller decision has been recorded yet.",
                "current_for_market":decision_for_market,"slot_start":decision_slot,
                "execution_stage":execution["stage"],
                "valid_from":decision.get("valid_from") if decision else None,"expires_at":decision.get("expires_at") if decision else None,
                "previous":assessment.get("previous")},
            "read_only_preview":preview,
            "learning":{"profile_window_end":profile_window,"profile_as_of":profile_as_of,
                "profile_complete_days":app.source.inputs.load_profile_complete_days,
                "profile_seeded":bool(profile_receipt),"profile_seed_schema":"tyn.load-profile.v1" if profile_receipt else None,
                "stored_observation_count":stored_count,"last_stored_observation_at":local_ts(stored_last),
                "latest_quality":{"home":bool(stored_quality[0]),"ac":bool(stored_quality[1]),
                    "pv":bool(stored_quality[2]),"soc":bool(stored_quality[3]),"ev":bool(stored_quality[4])} if stored_quality else None},
            "vo":{"quantities":qdetails,"stage":(((decision.get("vo") or {}).get("status") or
                ((decision.get("decision_engines") or {}).get("vo") or {}).get("stage")) if decision else
                (preview.get("vo_va") or {}).get("vo",{}).get("status") if observer_disarmed else None)},
            "va":d["va"],"va_current_grid":{"kw":current_va_grid,"slot_start":local_ts(current_va_slot) if current_va_slot is not None else None,"status":"current confirmed Va decision" if current_va_grid is not None else "not published"},"timeline":timeline,"history":history_rows,"chart_projection":("Current Va exchange is shown only for the confirmed current slot; no future signed grid-flow schedule is published. Vo is a display-only physical baseline, not a Va command schedule; last completed %s ago." % int(max(0,now-display_vo[1])) if display_vo else "Future physical-flow projection unavailable; no future signed grid-flow schedule is published.") ,"ev":ev,"forms":{"ev":[
                {"key":"method","label":"Planning method","type":"radio","options":[{"value":"SOC","label":"Start and target EV SoC"},{"value":"Duration","label":"Duration"}],"value":form_method,"enabled":True},
                {"key":"start_iso","label":"Scheduled start","type":"select","options":start_options,"value":start_default or (start_options[0]["value"] if start_options else ""),"enabled":bool(start_options)},
                {"key":"start_soc","label":"Start EV SoC (%)","type":"number","min":0,"max":100,"step":1,"value":round(float(local.get("ev_start_soc",20))),"enabled":True},
                {"key":"target_soc","label":"Target EV SoC (%)","type":"number","min":0,"max":100,"step":1,"value":round(float(local.get("ev_target_soc",80))),"enabled":True},
                {"key":"duration_hours","label":"Duration (hours)","type":"number","min":0.5,"max":24,"step":0.5,"value":local.get("ev_duration_hours") or 0.5,"enabled":True}]},
                "ac":ac,"manual":{"mode":app.d.get("manual_mode","auto"),"expires_at":local_ts(app.d.get("manual_until",0))},
            "sell_cutoff":{"soc":policy.cutoff,"explanation":"Persisted native Policy"},
            "settings":{"draft_status":"Changed" if (self.draft_policy!=policy or self.draft_settings!=settings or self.draft_calibration!=self.active_calibration or self.draft_curtailment!=self.active_curtailment) else "Clean",
                "validation":"Each staged field is validated before apply","last_result":self.last_settings_result,"revision":self.settings_revision,"draft_token":self.draft_token,"fields":fields,
                "active_ev_schedule_rules":self._ev_schedule_ui(settings.ev_schedule_rules),
                "ev_fields":ev_fields,"ac_fields":ac_fields,
                "reserve_blocks":self._blocks_ui(self.draft_policy.blocks),
                "sell_cutoff_percent":round(self.draft_policy.cutoff*100),
                "active":{"glide_enabled":bool(policy.glide),"reserve_blocks":active,
                    "sell_cutoff_percent":round(policy.cutoff*100),"spike_threshold":policy.spike,
                    "negative_import_threshold":policy.negative,"curtailment_threshold":self.active_curtailment,
                    "shading":bool(settings.pv_shading_enabled),"adaptive":bool(settings.pv_adaptive_enabled),
                    "charger_a":self.active_calibration["charger_a"],"ev_factor":self.active_calibration["factor"],
                    "kwh_per_soc":self.active_calibration["kwh_per_soc"],
                    "ac_cutoff_local":f"{settings.ac_cutoff_hour:02d}:{settings.ac_cutoff_minute:02d}",
                    "ac_schedule_summary":active_schedule_summary}},
            "forecast_readiness":{"status":forecast_status,"detail":forecast_detail,"interval_count":slot_count,
                "load_profile_complete_days":profile_days,"load_profile_dated":profile_is_dated,
                "pv_adjustment_qualification":pv_adjustment.get('adaptive_qualification')},
            "forecast_model":{"shading":self.draft_settings.pv_shading_enabled,"adaptive":self.draft_settings.pv_adaptive_enabled,"site_geometry":app.d.get("site_geometry_source","unavailable"),"detail":"Persisted app-owned ForecastSettings",
                "pv_adjustment":current_model_meta.get("pv_adjustment"),"adaptive_state":adaptive_state,
                "ev_schedule":current_model_meta.get("ev_schedule",{"status":"not available","issues":[],"overridden_occurrences":[]}),
                "learned_pv_active":current_model_meta.get("learned_pv_active"),
                "learned_pv_source":current_model_meta.get("learned_pv_source")},
            "health":{"status":"Plant inputs ready" if plant_inputs_ready else "Plant input gate blocked","detail":plant_detail,
                "freshness":("SOC qualified by native gateway liveness" if p.ready and p.soc_source=='plant_liveness_proxy' else
                             "SOC qualified by battery-power proxy" if p.ready and p.soc_source=='battery_power_proxy' else
                             "SOC fresh from HA state" if p.ready else "SOC freshness gate blocked decision"),
                "source_detail":"; ".join(f"{k}={v['status']}"+(f" ({v['age_seconds']:.0f}s)" if v['age_seconds'] is not None else "") for k,v in telemetry.items())},
            "telemetry":telemetry,
            "dispatch":{"readback":"Not enabled (observe-only)" if not control_enabled else ("Cached" if readback["fields"] else "Not yet observed"),
                "detail":"No device readback is claimed in observe-only mode." if not control_enabled else f"cached fields {len(readback['fields'])}; no UI gateway read","release_state":release_state,
                "readback_snapshot":readback},
            "diagnostics":[{"name":"Single owner","state":"native.Runtime","detail":"This dashboard holds the exact Runtime.ctrl instance."},
                {"name":"Observation transaction","state":app.errors.get("recorder","clear"),"detail":public_error(app.errors.get("recorder_detail","No recorder failure recorded."))},
                {"name":"Persisted native observations","state":str(stored_count),"detail":f"rows; last stored {local_ts(stored_last) or 'none'}; latest quality {stored_quality}"},
                {"name":"Readback","state":"Observe only" if not control_enabled else "Cached only","detail":"No device gateway is active." if not control_enabled else "Controller.readback_snapshot() returns values already read by the executor."},
                {"name":"Notifications","state":"Intents only","detail":"No notification transport call is made."},
                {"name":"Settings persistence","state":"Settings saved","detail":"app_settings transaction in the native Journal database."},
                {"name":"Manual plant dispatch","state":"Runtime owned","detail":"Runtime.manual_dispatch() selects a native mode; timed modes expire after ten minutes."},
                {"name":"Audit","state":str(audit_count)+" records","detail":"Latest app action outcomes from app_action_audit."}],
            "audit":audit})

    def audit_reject(self,action,payload,message):
        self._audit(action,payload,"rejected",message)

SUPERVISOR_INGRESS_PEER = "172.30.32.2"

def make_handler(snapshot: Callable[[], Mapping], dispatch: Callable[[str, dict], str | None], csrf: str):
    """Build a standard-library ingress handler over app-owned callbacks."""
    if not isinstance(csrf,str) or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}",csrf): raise ValueError("app token must be URL-safe and random")
    class Handler(BaseHTTPRequestHandler):
        server_version = "EnergyAppIngress/1"
        def log_message(self, *args): pass
        def _json(self, status: int, value: object):
            body=json.dumps(value,allow_nan=False,separators=(",", ":")).encode()
            self._json_body(status,body)
        def _json_body(self,status: int,body: bytes):
            self.send_response(status);self.send_header("Content-Type","application/json; charset=utf-8")
            self.send_header("Cache-Control","no-store");self.send_header("X-Content-Type-Options","nosniff")
            self.send_header("Content-Length",str(len(body)));self.end_headers();self.wfile.write(body)
        def _from_supervisor_ingress(self):
            # Use the actual TCP peer. Forwarded headers are intentionally ignored.
            override=getattr(self.server,"_tyn_test_peer_override",None)
            peer=override if override is not None else self.client_address[0]
            return peer == SUPERVISOR_INGRESS_PEER
        def do_GET(self):
            if not self._from_supervisor_ingress(): return self._json(403,{"error":"Supervisor ingress peer required"})
            if self.path == "/":
                body=dashboard_html(csrf);self.send_response(200);self.send_header("Content-Type","text/html; charset=utf-8")
                self.send_header("Cache-Control","no-store");self.send_header("X-Content-Type-Options","nosniff")
                self.send_header("Content-Security-Policy","default-src 'self'; connect-src 'self'; img-src 'self' data:; style-src 'unsafe-inline'; script-src 'unsafe-inline'")
                self.send_header("Content-Length",str(len(body)));self.end_headers();self.wfile.write(body);return
            if self.path == "/api/state":
                stage="snapshot"
                try:
                    payload=dict(snapshot())
                    stage="json_encode"
                    body=json.dumps(payload,allow_nan=False,separators=(",", ":")).encode()
                except Exception as exc:
                    # Do not disclose exception text, values, SQL, or entity IDs.
                    # The fixed stage plus exception class is enough to separate
                    # state-construction faults from non-JSON dashboard values.
                    exception_type=type(exc).__name__
                    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}",exception_type):
                        exception_type="Exception"
                    print(f"dashboard_state_error stage={stage} exception_type={exception_type}",flush=True)
                    self._json(503,{"error":"app state unavailable",
                        "diagnostic":{"stage":stage,"exception_type":exception_type}})
                    return
                self._json_body(200,body)
                return
            self._json(404,{"error":"not found"})
        def do_POST(self):
            if not self._from_supervisor_ingress(): return self._json(403,{"error":"Supervisor ingress peer required"})
            if self.path != "/api/action": return self._json(404,{"error":"not found"})
            supplied=self.headers.get("X-App-CSRF","")
            if not hmac.compare_digest(supplied,csrf): return self._json(403,{"error":"invalid app token"})
            try: size=int(self.headers.get("Content-Length","0"))
            except ValueError: return self._json(400,{"error":"invalid body length"})
            if not 1<=size<=8192: return self._json(413,{"error":"body size"})
            try: body=json.loads(self.rfile.read(size),parse_constant=lambda _x: (_ for _ in ()).throw(ValueError("invalid JSON number")))
            except Exception: return self._json(400,{"error":"invalid JSON"})
            if not isinstance(body,dict) or set(body)!={"action","payload"} or not isinstance(body["action"],str):
                return self._json(400,{"error":"invalid action envelope"})
            action,payload=body["action"],body["payload"]
            if not _valid_payload(action,payload): return self._json(400,{"error":"action is not in the app command schema"})
            try: message=dispatch(action,payload)
            except ActionPending as e:return self._json(503,e.body)
            except DraftConflict as e:return self._json(409,{"accepted":False,"completed":False,
                "status":"draft_conflict","message":str(e),"refresh_state":True})
            except PermissionError: return self._json(403,{"error":"action unavailable"})
            except ValueError as e: return self._json(400,{"error":str(e)})
            except Exception: return self._json(503,{"error":"app command could not be queued"})
            if isinstance(message,ActionReply):return self._json(message.status,message.body)
            return self._json(202,{"accepted":True,"message":message or "Queued by app command port"})
    return Handler


def make_server(app, host="0.0.0.0", port=8099, csrf=None):
    """Bind only behind Supervisor ingress; handlers admit its fixed TCP peer."""
    import secrets
    adapter=NativeDashboardRuntime(app)
    token=csrf or secrets.token_urlsafe(32)
    handler=make_handler(adapter.state,adapter.dispatch,token)
    server=ThreadingHTTPServer((host,port),handler)
    server.daemon_threads=True
    server.dashboard=adapter
    server.csrf_token=token
    return server
