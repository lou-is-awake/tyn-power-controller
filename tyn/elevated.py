"""Causal elevated-appliance detector and forecast overlay.

The thresholds and state transitions mirror the retired recorder automation:
complete aligned five-minute household/AC/EV buckets, 500 W immediate or two
350 W buckets, 1.7 kWh budget over two hours, 70/30 EWMA, and eight quiet
buckets before clearing. This module has no plant-control path.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from math import isfinite
from zoneinfo import ZoneInfo

@dataclass
class Event:
    active: int = 0
    start: int = 0
    last: int = 0
    observed_wh: float = 0.0
    quiet: int = 0
    previous_w: float = 0.0
    medium: int = 0
    recent_w: float = 0.0

def _clean(raw):
    if not isinstance(raw, dict): return Event()
    try:
        e=Event(int(raw.get('a',0)),int(raw.get('s',0)),int(raw.get('t',0)),
                float(raw.get('e',0)),int(raw.get('q',0)),float(raw.get('x',0)),
                int(raw.get('m',0)),float(raw.get('r',raw.get('x',0))))
        if (e.active not in (0,1) or min(e.start,e.last,e.quiet,e.medium)<0 or
            not all(isfinite(x) and x>=0 for x in (e.observed_wh,e.previous_w,e.recent_w)) or
            e.quiet>8 or e.medium>1): return Event()
        return e
    except (TypeError,ValueError,OverflowError): return Event()

def import_state(raw):
    """Validate the legacy non-authority event history for one-time migration."""
    if raw in (None,'',{}):return {'v':1,'a':0,'s':0,'t':0,'e':0.,'q':0,'x':0,'m':0,'r':0.}
    if not isinstance(raw,dict) or raw.get('v')!=1:
        raise ValueError('elevated event migration schema')
    required=('a','s','t','e','q','x','m','r')
    if any(k not in raw for k in required):raise ValueError('elevated event migration fields')
    if (type(raw['a']) is not int or type(raw['q']) is not int or type(raw['m']) is not int or
        any(not isinstance(raw[k],(int,float)) or isinstance(raw[k],bool) or not isfinite(float(raw[k])) or int(raw[k])!=float(raw[k]) for k in ('s','t')) or
        any(not isinstance(raw[k],(int,float)) or isinstance(raw[k],bool) or not isfinite(float(raw[k]))
            for k in ('e','x','r'))):raise ValueError('elevated event migration types')
    e=_clean(raw)
    if (e.active!=raw['a'] or e.start!=int(raw['s']) or e.last!=int(raw['t']) or e.quiet!=raw['q'] or
        e.medium!=raw['m'] or (raw.get('a')==1 and (not e.start or not e.last))):
        raise ValueError('elevated event migration values')
    return {'v':1,'a':e.active,'s':e.start,'t':e.last,'e':e.observed_wh,
            'q':e.quiet,'x':e.previous_w,'m':e.medium,'r':e.recent_w}

def update(raw, buckets, profile_w, tick, timezone_name='Australia/Sydney'):
    """Process new complete rows and return (persistable state, uplift interval).

    Rows use aligned epoch `start`, with `home_w` already excluding EV, AC
    mean watts, and EV min/max watts. A missing bucket is never filled.
    """
    e=_clean(raw)
    profile=tuple(float(x)*1000 for x in profile_w)
    if len(profile)!=24 or any(not isfinite(x) or x<0 for x in profile):
        raise ValueError('elevated detector requires a valid 24-hour base profile')
    for row in sorted(buckets,key=lambda x:x['start']):
        start=int(row['start']); finish=start+300
        vals=(row['home_w'],row['ac_w'],row['ev_min_w'],row['ev_max_w'])
        if start%300 or not all(isinstance(x,(int,float)) and isfinite(x) for x in vals): continue
        if e.last and finish<=e.last: continue
        if e.last and finish-e.last>600:
            e=Event()
        elif e.last and finish-e.last>300:
            e.medium=0; e.quiet=0
        # EV session start/stop buckets are not evidence of an appliance event.
        if row['ev_min_w']<=200<row['ev_max_w']:
            e.medium=0; e.quiet=0; e.last=finish
            continue
        from datetime import datetime
        hour=datetime.fromtimestamp(start,ZoneInfo(timezone_name)).hour
        base_w=profile[hour]
        active_ac_w=max(float(row['ac_w'])-12,0)
        excess=max(float(row['home_w'])-active_ac_w-base_w,0)
        medium_ready=(not e.active and e.medium>=1 and e.last==start and excess>=350)
        if not e.active and (excess>=500 or medium_ready):
            e.active=1; e.start=start-300 if medium_ready else start
            e.observed_wh=(excess+(e.previous_w if medium_ready else 0))/12
            e.quiet=0; e.recent_w=excess; e.medium=0
        elif e.active:
            e.observed_wh+=excess/12
            e.quiet=e.quiet+1 if excess<=200 else 0
            e.recent_w=.7*e.recent_w+.3*excess
            e.medium=0
            if e.quiet>=8:
                e=Event(last=finish,previous_w=excess)
                continue
        else:
            e.medium=1 if excess>=350 else 0
            e.recent_w=0
        e.previous_w=excess; e.last=finish
    if e.active and (not e.last or int(tick)-e.last>900): e=Event()
    # Legacy compact helper representation stores the accumulated excess in Wh.
    state={'v':1,'a':e.active,'s':e.start,'t':e.last,'e':round(e.observed_wh,2),
           'q':e.quiet,'x':round(e.previous_w),'m':e.medium,'r':round(e.recent_w,1)}
    if not e.active or not e.start or not 0<e.last<=tick or tick-e.last>900:
        return state,()
    forecast_start=int(tick//300)*300
    remaining=max(1700-e.observed_wh,0)
    nominal_end=e.start+7200
    if remaining>0 and nominal_end>forecast_start:
        rate=remaining*3600/(nominal_end-forecast_start)
        if rate>3000:
            rate_w=3000.; end=forecast_start+remaining*3600/3000.
        else: rate_w=rate; end=nominal_end
    else:
        rate_w=min(max(e.previous_w,850.),3000.); end=forecast_start+1800
    if e.quiet>=2:
        quiet_factor=min(max((8-e.quiet)/7,0),1)
        rate_w=min(rate_w,max(e.recent_w,0))*quiet_factor
        end=min(end,forecast_start+1800)
    return state,(('elevated-appliance',forecast_start,float(end),rate_w/1000),) if rate_w>0 and end>forecast_start else ()

