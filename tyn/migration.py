"""Pure compilers for local V5 observations. No network or actuator access."""
from datetime import datetime,timedelta
from zoneinfo import ZoneInfo
from math import log,isfinite
from dataclasses import dataclass,replace
from statistics import mean
import json
import hashlib
import os,sqlite3
import time
Z=ZoneInfo("Australia/Sydney")
def dt(t):return datetime.fromtimestamp(t,Z)
def ac_assessment_day(t):
    """Legacy AC preference window: 09:00 Sydney to the next 09:00."""
    local=dt(t)
    if local.hour<9:local-=timedelta(days=1)
    return local.date().isoformat()
def num(x):
    if isinstance(x,bool) or not isfinite(float(x)):raise ValueError('invalid number')
    return float(x)
def stamp(x):
    d=datetime.fromisoformat(x)
    if d.tzinfo is None:raise ValueError('offset required')
    return d.timestamp()

def local_timestamp(x):
    """Parse the app's local datetime helper without guessing DST folds."""
    d=datetime.fromisoformat(x)
    if d.tzinfo is not None:return d.timestamp()
    zone=ZoneInfo('Australia/Sydney')
    a=d.replace(tzinfo=zone,fold=0);b=d.replace(tzinfo=zone,fold=1)
    if a.utcoffset()!=b.utcoffset():raise ValueError('ambiguous local session time')
    if a.astimezone(ZoneInfo('UTC')).astimezone(zone).replace(tzinfo=None)!=d:
        raise ValueError('nonexistent local session time')
    return a.timestamp()

def compile_base(home,ac,end):
    """Recorder hourly means in kW. Caller keeps prior profile if incomplete."""
    stop=dt(end)
    start=(stop-timedelta(days=7)).timestamp()
    if stop!=stop.replace(hour=0,minute=0,second=0,microsecond=0) or len(home)!=len(ac) or len(home)!=(end-start)/3600:
        raise ValueError('seven complete local days required')
    bins=[[] for _ in range(24)]
    for j,(h,a) in enumerate(zip(home,ac)):
        t=start+j*3600
        if stamp(h['start'])!=t or stamp(a['start'])!=t:raise ValueError('recorder gap')
        bins[dt(t).hour].append(max(0,num(h['mean'])-max(0,num(a['mean'])-.012)))
    if min(map(len,bins))<6:raise ValueError('coverage')
    return tuple(round(mean(b)*1000)/1000 for b in bins)

def validate_profile_seed(value,now=None):
    """Validate a private, one-time profile summary with dated Recorder evidence.

    The full 168-point Recorder response is not polled or stored by TYN Power Controller. The
    operator imports the resulting 24 hourly means together with the trace
    metadata that attests how the aligned seven-day summary was produced.
    """
    if isinstance(value,str):
        try:value=json.loads(value or '{}')
        except json.JSONDecodeError as exc:raise ValueError('profile_seed JSON') from exc
    if not isinstance(value,dict):raise ValueError('profile_seed must be an object')
    required={'schema','window_start','window_end','completed_at','hourly_mean_kw','evidence'}
    if set(value)!=required or value.get('schema') not in ('tyn.load-profile.v1','kairos.load-profile.v1'):
        raise ValueError('profile_seed schema or fields')
    start=stamp(value['window_start']);end=stamp(value['window_end']);completed=stamp(value['completed_at'])
    local_start=dt(start);local_end=dt(end)
    if any((local_start.hour,local_start.minute,local_start.second,local_start.microsecond)) or any((local_end.hour,local_end.minute,local_end.second,local_end.microsecond)):
        raise ValueError('profile_seed window must use aligned local midnights')
    if (local_end.date()-local_start.date()).days!=7 or end<=start:
        raise ValueError('profile_seed requires exactly seven local calendar days')
    if completed<end:raise ValueError('profile_seed completion precedes window end')
    if now is not None and (completed>now or now-completed>8*86400):
        raise ValueError('profile_seed completion is future-dated or stale')
    profile=value['hourly_mean_kw']
    if not isinstance(profile,list) or len(profile)!=24:
        raise ValueError('profile_seed requires exactly 24 hourly means')
    profile=tuple(num(x) for x in profile)
    if min(profile)<0 or max(profile)>20:raise ValueError('profile_seed hourly mean range')
    evidence=value['evidence']
    if not isinstance(evidence,dict) or set(evidence)!={'source','hourly_records','complete','aligned','trace_ref','statistic_ids','formula'}:
        raise ValueError('profile_seed evidence fields')
    if evidence.get('source')!='recorder.get_statistics' or evidence.get('hourly_records')!=168:
        raise ValueError('profile_seed Recorder evidence source/count')
    if evidence.get('complete') is not True or evidence.get('aligned') is not True:
        raise ValueError('profile_seed Recorder evidence is incomplete or unaligned')
    trace=evidence.get('trace_ref')
    ids=evidence.get('statistic_ids')
    formula='max(0, home_ex_ev_mean_kw - max(0, ac_mean_kw - 0.012))'
    if not isinstance(trace,str) or not trace.strip() or len(trace)>256:
        raise ValueError('profile_seed Recorder trace reference')
    if not isinstance(ids,dict) or set(ids)!={'home_ex_ev','ac'} or any(not isinstance(x,str) or not x.strip() or len(x)>256 for x in ids.values()) or ids['home_ex_ev']==ids['ac']:
        raise ValueError('profile_seed Recorder statistic IDs')
    if evidence.get('formula')!=formula:raise ValueError('profile_seed base-profile formula')
    return {'profile_kw':profile,'profile_window_end':end,'profile_as_of':completed,
        'evidence':{'source':'recorder.get_statistics','hourly_records':168,'trace_ref':trace.strip(),
                    'statistic_ids':{k:v.strip() for k,v in ids.items()},'window_start':value['window_start'],
                    'window_end':value['window_end'],'completed_at':value['completed_at']}}

def weather(rows,now):
    """Already normalized BOM hourly Celsius and percentage RH. None means retain."""
    day=dt(now).replace(hour=0,minute=0,second=0,microsecond=0)
    begin=day.replace(hour=23).timestamp()
    finish=(day+timedelta(days=1,hours=7,minutes=30)).timestamp()
    heat={};cool=[]
    for row in rows:
        try:t=stamp(row['datetime']);temp=num(row['temperature'])
        except (KeyError,TypeError,ValueError):continue
        if begin<=t<=finish:heat[t]=temp
        if not max(day.replace(hour=15).timestamp(),now-900)<=t<=day.replace(hour=22).timestamp():continue
        try:rh=num(row['humidity'])
        except (KeyError,TypeError,ValueError):continue
        if 0<rh<=100 and temp!=-243.04:
            g=log(rh/100)+17.625*temp/(243.04+temp)
            cool.append(temp>=27 or (temp>=24 and 243.04*g/(17.625-g)>=17))
    valid=len(heat)>=7 and min(heat)<=begin+1800 and max(heat)>=finish-1800
    return (min(heat.values())<=9 if valid else None,any(cool) if cool else None)

def evening(i,now,rows,*,manual_heat=False,manual_cool=False,continuation='',prior_day=None):
    local=dt(now)
    day=local.replace(hour=0,minute=0,second=0,microsecond=0)
    if local.hour<9:day-=timedelta(days=1)
    h,c=weather(rows,now)
    def choose(old,val,manual):
        if manual:return old
        if prior_day is not None and prior_day!=day.date():old=False
        if local.hour<9 or val is None:return old
        return val or (local.hour>=17 and old)
    heat=choose(i.ac_heating_expected,h,manual_heat)
    cool=choose(i.ac_cooling_expected,c,manual_cool)
    if continuation=='Heating' and not manual_heat:heat=True
    if continuation=='Cooling' and not manual_cool:cool=True
    kind='heating' if heat and (manual_heat or not (cool and manual_cool)) else 'cooling' if cool else ''
    windows=[]
    if kind:
        heating=kind=='heating'
        cont=continuation.lower()==kind
        start=day.replace(hour=23 if heating and not cont else 17).timestamp()
        stop=(day+timedelta(days=1,hours=7,minutes=30)).timestamp()
        high=start+(0 if cont and not (manual_heat if heating else manual_cool) else 1800 if heating else 5400)
        late=day.replace(hour=23).timestamp()
        if high>start:windows.append((start,high,1.1 if heating else 2.,kind))
        if high<late:windows.append((high,late,.7 if heating else 1.,kind))
        windows.append((max(high,late),stop,.7,kind))
    return replace(i,ac_heating_expected=heat,ac_cooling_expected=cool,
                   ac_intervals=tuple(windows),ac_heating_weather_ok=h is True,ac_cooling_weather_ok=c is True)

@dataclass
class Session:
    active:bool=False
    pending:float|None=None
    start:float=0.
    baseline:float|None=None
    last:float|None=None
    def sample(self,i,t,total_kw,ac_kw,current,factor,voltage,reported,meter=None):
        if self.last is not None and t<self.last:raise ValueError('out of order')
        if self.last is not None and t-self.last>60:self.pending=None
        self.last=t
        if ac_kw is None and not self.active:
            self.pending=None
            return replace(i,ev_active=False,ev_candidate_since=0.,ev_detected_kw=0.)
        residual=max(0.,num(total_kw)-(num(ac_kw) if ac_kw is not None else 0))
        change=residual<5.5 if self.active else residual>5.5
        if not change:self.pending=None
        elif self.pending is None:self.pending=t
        elif t-self.pending>=60:
            self.active=not self.active
            self.pending=None
            if self.active:self.start=t;self.baseline=meter
        v=voltage if voltage is not None and reported is not None and 180<=voltage<=270 and 0<=t-reported<180 else 240
        f=factor if factor is not None and .9<=factor<=1 else .97
        kw=round(min(7.3,num(current)*f*v/1000),3) if self.active else 0.
        return replace(i,ev_active=self.active,ev_detected_kw=kw,ev_active_until=t+1800 if self.active else 0.,
            ev_session_started_at=self.start,ev_session_energy_start_kwh=self.baseline,ev_meter_energy_kwh=meter,
            ev_ac_available=ac_kw is not None,ev_ac_power_kw=ac_kw or 0.,ev_total_load_kw=total_kw,ev_candidate_since=0.)

def learned(i,st,now,shade):
    reason='qualified'
    try:
        if not isinstance(st,dict):raise ValueError('state missing')
        if st['p']!=i.pv_issued_at:reason='Solcast issue timestamp mismatch'
        elif st['q']!=int(shade):reason='shade setting mismatch'
        elif st['u']!=1:reason='adaptive setting disabled in source state'
        elif not 0<=now-num(st['g'])<=420:reason='learner generation outside 420-second validity'
        elif dt(st['t']).date()!=dt(now).date():reason='learned state is from another local day'
        elif not 0<=num(st['m'])<=.7:reason='correction outside 0–70 percent'
        elif not 60<=num(st['h'])<=180:reason='persistence outside 60–180 minutes'
        elif st['t']>now:reason='learned state timestamp is in the future'
    except (KeyError,TypeError,ValueError):reason='learned state missing or malformed'
    valid=reason=='qualified'
    return replace(i,learned_pv_valid=valid,learned_pv_reduction=num(st['m']) if valid else 0.,
        learned_pv_as_of=st['t'] if valid else 0.,learned_pv_consecutive_points=3 if valid and st['m'] else 0,
        learned_pv_source='qualified_v5' if valid else '',learned_pv_qualification=reason)

def update(old,tick,poll,shade,enabled,ob,assessment,generated):
    """Consumes a completed five-minute assessment after the upstream safety gate."""
    st=dict(t=tick,p=poll,q=int(shade),u=int(enabled),g=generated,m=0.,h=90,s=0,f=0.,a=0.,r=0)
    if not (enabled and old.get('p')==poll and old.get('q')==st['q'] and old.get('u')==1 and
            old.get('t')==tick-300 and dt(tick-300).date()==dt(tick).date()):return st
    m,h,s,f,a,r=(old[k] for k in ('m','h','s','f','a','r'))
    try:
        fw=num(ob['w'])*num(ob['k']);aw=num(assessment['actual'])
        ok=(assessment['reason']=='usable' and ob['t']==tick-300 and ob['p']==poll and
            0<=tick-255-num(ob['j'])<=345 and 0<=ob['k']<=1 and fw>=500 and aw>=0)
    except (KeyError,TypeError,ValueError):ok=False
    if not ok:
        m*=.8;h=max(60,h-15);s=f=a=r=0
    else:
        e=max(-1.,min(.95,1-aw/fw))
        if not m:
            if e>.2 and fw-aw>=400:
                s+=1;f+=fw;a+=aw
                if s>=3:m=min(.7,.45*(1-a/f));h=90;s=f=a=r=0
            else:s=f=a=0
        elif e<=.1:
            r+=1
            if r>=2:m=0
            else:m*=.65;h=max(60,h-15)
        elif e>=m+.05 and fw-aw>=400:r=0;m=min(.7,m+.25*(e-m));h=min(180,h+15)
        elif e<m-.05:
            r+=1
            if r>=2:m=max(0,m+.35*(e-m));h=max(60,h-15)
        else:r=0;h=min(180,h+5)
    if m<.03:m=0;h=90;r=0
    st.update(m=round(m,10),h=h,s=s,f=f,a=a,r=r)
    return st

def import_local(states,keys,now=None):
    def read(k):return states[keys[k]]['state']
    def flag(k):return {'on':True,'off':False}[read(k)]
    base=tuple(num(w)/1000 for w in json.loads(read('profile')))
    if len(base)!=24 or min(base)<0 or max(base)>20:raise ValueError('profile')
    shaded=json.loads(read('shaded'));raw=json.loads(read('raw'));observation=json.loads(read('observed'))
    if any(not isinstance(x,dict) for x in (shaded,raw,observation)):raise ValueError('learned model state')
    charger=num(read('amps'));factor=num(read('factor'));meter=num(read('meter'))
    if not 0<charger<=80 or not .9<=factor<=1 or meter<0:raise ValueError('EV migration settings')
    continuation=read('continuation');phase_name=read('phase')
    if not isinstance(continuation,str) or not isinstance(phase_name,str):raise ValueError('AC migration settings')
    from elevated import import_state
    try:elevated_event=import_state(json.loads(read('elevated_event') or '{}'))
    except (TypeError,ValueError,json.JSONDecodeError) as exc:raise ValueError('elevated event migration state') from exc
    ev_target=num(read('ev_target_soc'));ev_start_soc=num(read('ev_start_soc'));ev_duration=num(read('ev_duration'))
    ev_energy_per_soc=num(read('ev_energy_per_soc'))
    if not 0<=ev_target<=100 or not 0<=ev_start_soc<=100 or not 0<=ev_duration<=24 or not .1<=ev_energy_per_soc<=5:
        raise ValueError('EV planning preference settings')
    ev_method=read('ev_method');ev_start_time=read('ev_start_time')
    if not isinstance(ev_method,str) or not isinstance(ev_start_time,str) or len(ev_method)>80 or len(ev_start_time)>80:
        raise ValueError('EV planning preference labels')
    # Optional legacy AC forecast overrides are preferences, not actuator
    # authority. Preserve an active flag only when HA's state-change timestamp
    # proves that it belongs to the current Sydney day.
    now=time.time() if now is None else num(now)
    assessment_day=ac_assessment_day(now)
    def active_assessment_day(k):
        if k not in keys or read(k)!='on':return False
        try:
            changed=stamp(states[keys[k]]['last_changed'])
            return changed<=now and ac_assessment_day(changed)==assessment_day
        except (KeyError,TypeError,ValueError):return False
    manual_heat=active_assessment_day('manual_heat')
    manual_cool=active_assessment_day('manual_cool')
    return dict(profile_kw=base,profile_as_of=None,shade=flag('shade'),adaptive=flag('adaptive'),
        shaded=shaded,raw=raw,observation=observation,
        charger_a=charger,factor=factor,active=flag('active'),
        meter_baseline=meter,continuation=continuation,phase=phase_name,
        sustain=flag('sustain'),elevated_event=elevated_event,
        ev_target_soc=ev_target,ev_start_soc=ev_start_soc,ev_duration_hours=ev_duration,
        ev_energy_per_soc_kwh=ev_energy_per_soc,kwh_per_soc=ev_energy_per_soc,ev_plan_method=ev_method,
        ev_plan_start_time=ev_start_time,
        manual_heat=manual_heat,manual_cool=manual_cool,
        manual_ac_day=assessment_day if manual_heat or manual_cool else None,
        manual_ac_scope='sydney_09_assessment_v1' if manual_heat or manual_cool else None)

def commit_startup_migration(db,seed):
    """Atomically install the validated helper snapshot exactly once.

    Only preferences, learned state and a metered-session handover are accepted.
    Commands, authority, arm state, manual mode, timers and prices are rejected.
    A restart never overwrites an existing local state with another HA snapshot.
    """
    forbidden={'armed','arm_requested','manual_mode','manual_until','force_intent',
               'intent','target','release_latch','price_cache','authority','generation'}
    if forbidden & set(seed):raise ValueError('authority is not migratable')
    encoded=json.dumps(dict(local=seed,ac={},ev={},events=[]),allow_nan=False,
                       sort_keys=True,separators=(',',':'))
    snapshot=json.dumps(seed,allow_nan=False,sort_keys=True,separators=(',',':'))
    digest=hashlib.sha256(snapshot.encode()).hexdigest()
    db.execute('BEGIN IMMEDIATE')
    try:
        db.execute('CREATE TABLE IF NOT EXISTS forecast_state(id INTEGER PRIMARY KEY, data TEXT)')
        db.execute('CREATE TABLE IF NOT EXISTS startup_migration(version INTEGER PRIMARY KEY, digest TEXT NOT NULL, snapshot TEXT)')
        columns={r[1] for r in db.execute('PRAGMA table_info(startup_migration)')}
        if 'snapshot' not in columns:db.execute('ALTER TABLE startup_migration ADD COLUMN snapshot TEXT')
        row=db.execute('SELECT data FROM forecast_state WHERE id=1').fetchone()
        if row is None:
            db.execute('INSERT INTO forecast_state VALUES(1,?)',(encoded,))
            db.execute('INSERT OR IGNORE INTO startup_migration(version,digest,snapshot) VALUES(1,?,?)',(digest,snapshot))
        else:
            # Validate existing JSON before declaring it a completed migration.
            old=json.loads(row[0])
            if not isinstance(old,dict) or not isinstance(old.get('local'),dict):
                raise ValueError('persisted migration state invalid')
            if not db.execute('SELECT 1 FROM startup_migration WHERE version=1').fetchone():
                # Upgrade an earlier local-state row without losing its latest
                # learning/session data. Current policy/plans are authoritative;
                # transient/manual authority from the prior process is cleared.
                transient={'armed','arm_requested','manual_mode','manual_until','force_intent',
                           'intent','target','release_latch','price_cache','authority','generation'}
                merged=dict(seed)
                merged.update({k:v for k,v in old['local'].items() if k not in transient
                               and k not in {'policy_snapshot','startup_plans'}})
                merged['policy_snapshot']=seed['policy_snapshot']
                merged['startup_plans']=seed['startup_plans']
                old['local']=merged
                db.execute('UPDATE forecast_state SET data=? WHERE id=1',
                           (json.dumps(old,allow_nan=False,sort_keys=True,separators=(',',':')),))
                old_snapshot=json.dumps(merged,allow_nan=False,sort_keys=True,separators=(',',':'))
                old_digest=hashlib.sha256(old_snapshot.encode()).hexdigest()
                db.execute('INSERT INTO startup_migration(version,digest,snapshot) VALUES(1,?,?)',(old_digest,old_snapshot))
            else:
                receipt=db.execute('SELECT digest,snapshot FROM startup_migration WHERE version=1').fetchone()
                if not receipt[1]:
                    merged=dict(seed)
                    merged.update({k:v for k,v in old['local'].items()
                                   if k not in {'armed','arm_requested','manual_mode','manual_until',
                                                'force_intent','intent','target','release_latch',
                                                'price_cache','authority','generation',
                                                'policy_snapshot','startup_plans'}})
                    merged['policy_snapshot']=seed['policy_snapshot'];merged['startup_plans']=seed['startup_plans']
                    old['local']=merged
                    db.execute('UPDATE forecast_state SET data=? WHERE id=1',
                               (json.dumps(old,allow_nan=False,sort_keys=True,separators=(',',':')),))
                    snap=json.dumps(merged,allow_nan=False,sort_keys=True,separators=(',',':'))
                    db.execute('UPDATE startup_migration SET digest=?,snapshot=? WHERE version=1',
                               (hashlib.sha256(snap.encode()).hexdigest(),snap))
        db.commit()
    except BaseException:
        db.rollback()
        raise

def load_startup_migration(path):
    """Read a completed, versioned `/data` migration without contacting HA."""
    if path==':memory:' or not os.path.exists(path):return None
    db=sqlite3.connect('file:'+os.path.abspath(path)+'?mode=ro',uri=True,timeout=2)
    try:
        try:
            row=db.execute('SELECT data FROM forecast_state WHERE id=1').fetchone()
            receipt=db.execute('SELECT digest,snapshot FROM startup_migration WHERE version=1').fetchone()
        except sqlite3.Error:return None
        if not row or not receipt:return None
        snapshot=receipt[1]
        if not snapshot or hashlib.sha256(snapshot.encode()).hexdigest()!=receipt[0]:
            raise ValueError('persisted migration digest mismatch')
        seed=json.loads(snapshot)
        if not isinstance(seed,dict) or not isinstance(seed.get('policy_snapshot'),dict):
            raise ValueError('persisted migration has no policy snapshot')
        if not re_full_sha(receipt[0]):raise ValueError('migration receipt invalid')
        return seed
    finally:db.close()

def re_full_sha(value):
    return isinstance(value,str) and len(value)==64 and all(c in '0123456789abcdef' for c in value)
