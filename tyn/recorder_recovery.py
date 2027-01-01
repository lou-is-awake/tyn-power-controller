"""Bounded, read-only reconstruction of qualified adaptive-PV intervals.

This module never changes the live plant or dispatch state. Recorder states
are treated as held values only when an explicit prior state covers the bin;
unknown/unavailable transitions invalidate that bin.
"""
from math import isfinite
from migration import dt,stamp,update
from host import value

WINDOW=2*3600
ROLES=('pv','soc','power_now','poll','running','grid','remote','field','ems','alarms')

def _at(rows,ts):
    chosen=None
    for row in rows:
        t=stamp(row.get('last_updated') or row.get('last_changed'))
        if t>ts:break
        chosen=(t,row)
    if chosen is None:return None
    t,row=chosen
    if str(row.get('state','')).lower() in ('unknown','unavailable','none',''):
        return None
    return t,row

def _series(rows,start,end):
    """Validated piecewise-constant state segments covering [start,end)."""
    current=_at(rows,start)
    if current is None:return None
    points=[(start,current[1])]
    for row in rows:
        t=stamp(row.get('last_updated') or row.get('last_changed'))
        if start<t<end:points.append((t,row))
    out=[]
    for i,(a,row) in enumerate(points):
        b=points[i+1][0] if i+1<len(points) else end
        if b<=a or str(row.get('state','')).lower() in ('unknown','unavailable','none',''):
            return None
        out.append((a,b,row))
    return out

def _mean(rows,start,end,unit,low=0,high=None):
    segs=_series(rows,start,end)
    if not segs:return None
    weighted=0.;minimum=float('inf');maximum=-float('inf')
    for a,b,row in segs:
        try:
            v=value(row,unit)
            if not isfinite(v) or v<low or high is not None and v>high:return None
        except (KeyError,TypeError,ValueError,OverflowError):return None
        weighted+=v*(b-a);minimum=min(minimum,v);maximum=max(maximum,v)
    return dict(start=start,end=end,mean=weighted/(end-start),min=minimum,max=maximum)

def _constant(rows,start,end,expected):
    segs=_series(rows,start,end)
    last=_at(rows,end)
    return bool(segs) and last is not None and last[1].get('state')==expected and all(row.get('state')==expected for _,_,row in segs)

def recovery_window(checkpoint,now):
    """Query sufficiently early for original report age and through assessment."""
    if not isinstance(checkpoint,(int,float)) or not 0<=checkpoint<=now:return None
    end=int((now-45)//300)*300
    midnight=dt(now).replace(hour=0,minute=0,second=0,microsecond=0).timestamp()
    # A missing/older checkpoint does not prevent rebuilding a bounded model
    # from HA evidence. Never transfer yesterday's learned correction.
    start=max(int(checkpoint//300)*300,end-WINDOW,int(midnight))
    if end<=start:return None
    return start-360,end+45

def config_key(inputs,settings):
    # Inputs are replaced continually as native readings arrive; only compare
    # settings and static geometry on which historical learning depends.
    return (settings.pv_shading_enabled,settings.pv_adaptive_enabled,
            settings.pv_shading_horizon_azimuth_deg,settings.pv_shading_horizon_altitude_deg,
            settings.timezone_name,inputs.latitude_deg,inputs.longitude_deg,inputs.pv_shade_factors)

def _observation(rows,poll_rows,obs_at,start,end):
    report=_at(rows,obs_at)
    issue=_at(poll_rows,obs_at)
    assessment_at=end+45
    final=_at(poll_rows,assessment_at)
    if report is None or issue is None or final is None:return None
    t,row=report
    # A synthetic carry-in at the query boundary is never fresh: the
    # recovery window starts more than 345 seconds before this observation.
    try:
        w=value(row,'W')
        p=stamp(issue[1]['state'])
        if not (0<=obs_at-t<=345 and 0<p<=obs_at and w>=0 and isfinite(w)):return None
        # The original assessment validates the observation against the issue
        # then current; any intervening revision or unavailable state rejects
        # this interval, not subsequent independently qualified intervals.
        if final[1]['state']!=issue[1]['state'] or not _constant(
                poll_rows,obs_at,assessment_at,issue[1]['state']):return None
        return dict(t=start,p=p,j=t,w=w,v=True)
    except (KeyError,TypeError,ValueError,OverflowError):return None

def _valid_history(history):
    if not isinstance(history,dict) or set(history)!=set(ROLES):return False
    for rows in history.values():
        if not isinstance(rows,list) or not rows:return False
        try:
            ts=[stamp(r.get('last_updated') or r.get('last_changed')) for r in rows]
            if any(not isfinite(x) for x in ts) or any(b<=a for a,b in zip(ts,ts[1:])):return False
        except (AttributeError,TypeError,ValueError,OverflowError):return False
    return True

def replay(source,old_local,history,now):
    """Return a candidate copy of local state from at most two hours of HA history.

    No partial candidate is returned: every query role, time boundary, and
    source setting is validated before replay. A caller must checkpoint-check
    and apply the returned mapping atomically under its normal serialization.
    """
    if not _valid_history(history):return None
    old_local=dict(old_local)
    base_t=min((old_local.get(k) or {}).get('t',0) for k in ('raw','shaded'))
    window=recovery_window(base_t,now)
    if window is None:return None
    start,end=window[0]+360,window[1]-45
    result=dict(old_local)
    # Longer interruptions and empty installs start from recent authoritative
    # history, not an arbitrarily old correction or stale deficit streak.
    rebuilding=set()
    for key in ('raw','shaded'):
        prior=result.get(key) or {}
        checkpoint=prior.get('t',0)
        if not checkpoint or checkpoint<start or dt(checkpoint).date()!=dt(now).date():
            rebuilding.add(key)
            result[key]={}
    for tick in range(start+300,end+1,300):
        a,b=tick-300,tick
        obs_at=a+45
        assessed=b+45
        if dt(a).date()!=dt(b).date():
            _reject_bin(result,tick,source,assessed)
            continue
        ob=_observation(history['power_now'],history['poll'],obs_at,a,b)
        pv=_mean(history['pv'],a,b,'W',0)
        soc=_mean(history['soc'],a,b,'%',0,100)
        if ob is None or pv is None or soc is None:
            _reject_bin(result,tick,source,assessed)
            continue
        if not (_constant(history['running'],a,assessed,'Normal') and
                _constant(history['grid'],a,assessed,'On Grid') and
                _constant(history['remote'],a,assessed,'on') and
                _constant(history['field'],a,assessed,'estimate') and
                _constant(history['ems'],a,assessed,'Remote EMS') and
                _constant(history['alarms'],a,assessed,'No Alarm')):
            _reject_bin(result,tick,source,assessed)
            continue
        # High SOC is potentially curtailed. There is no approved historical
        # export-cap binding yet, so never infer curtailment policy from FIT.
        if (soc['max']>=98 or _mean(history['pv'],b,assessed,'W',0) is None or
                _mean(history['soc'],b,assessed,'%',0,100) is None):
            _reject_bin(result,tick,source,assessed)
            continue
        try:
            poll=ob['p']
            if source.settings.pv_shading_enabled and not source.inputs.pv_shade_factors and None in (source.inputs.latitude_deg,source.inputs.longitude_deg):
                _reject_bin(result,tick,source,assessed)
                continue
            from forecaster import Forecast
            if source.settings.pv_shading_enabled and source.inputs.pv_shade_factors and not (
                    min(x[0] for x in source.inputs.pv_shade_factors)<=a+150<=max(x[0] for x in source.inputs.pv_shade_factors)):
                _reject_bin(result,tick,source,assessed)
                continue
            shade=Forecast(source.inputs,source.settings)._shade_factor(a+150)
            ob.update(k=shade,q=int(source.settings.pv_shading_enabled),
                      u=int(source.settings.pv_adaptive_enabled))
            if ob['w']*shade<500:
                _reject_bin(result,tick,source,assessed)
                continue
            assessment=dict(reason='usable',actual=pv['mean'])
            # Preserve exact bin/source times; no current or post-reconnect
            # sensor value is substituted for a missing historical report.
            for key,is_shaded in (('raw',False),('shaded',True)):
                prior=result.get(key,{})
                if prior.get('t',0)>=tick:continue
                candidate=dict(ob)
                if not is_shaded:candidate['k']=1.
                result[key]=update(prior,tick,poll,is_shaded,
                    source.settings.pv_adaptive_enabled,candidate,assessment,assessed)
        except (KeyError,TypeError,ValueError,OverflowError):
            return None
    # Missing historical evidence cannot erase the last qualified durable
    # correction (even though normal validity may prevent its application).
    for key in rebuilding:
        if not result.get(key,{}).get('t',0):result[key]=old_local.get(key) or {}
    if not any((result.get(k) or {}).get('t',0)>(old_local.get(k) or {}).get('t',0)
               for k in ('raw','shaded')) and rebuilding=={'raw','shaded'}:return None
    return result

def _reject_bin(result,tick,source,generated):
    """Break a deficit streak without advancing the last qualified timestamp."""
    for key,shade in (('raw',False),('shaded',True)):
        prior=result.get(key,{})
        if prior.get('t',0)>=tick:continue
        result[key]=update(prior,tick,prior.get('p',0),shade,
            source.settings.pv_adaptive_enabled,{},
            {'reason':'missing_or_invalid','actual':-1},generated)
