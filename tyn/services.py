"""Local forecast state. Caller supplies clock, private settings and meter samples."""
from dataclasses import asdict, replace
from datetime import timedelta
import json
import logging,threading
from migration import Session,dt,num,weather,evening,compile_base,update,stamp
from host import value


class AuthoritativeProfile:
    """One off-lock HA Recorder read per local date/connection generation.

    The worker owns no runtime or SQLite reference. Runtime stages only its
    validated immutable 24-hour profile. A committed profile date is the
    durable acceptance marker; losing a transaction does not lose the result.
    """
    def __init__(self,reader):
        self.reader=reader
        self.lock=threading.Lock();self.requested=threading.Event()
        self.generation=0;self.connected=False
        self.key=None;self.pending=None;self.result=None
        self.log=logging.getLogger('tyn.profile')

    def new_connection(self):
        with self.lock:
            self.generation+=1;self.connected=True
            self.key=self.pending=self.result=None

    def disconnected(self):
        with self.lock:
            self.connected=False
            self.key=self.pending=self.result=None

    def request(self,start,end):
        with self.lock:
            if not self.connected:return ('pending',None)
            key=(self.generation,start,end)
            if self.key!=key:
                self.key=self.pending=key;self.result=None;self.requested.set()
            return self.result if self.result is not None else ('pending',None)

    def run(self,stopped):
        while not stopped.is_set():
            if not self.requested.wait(.5):continue
            with self.lock:
                job=self.pending;self.pending=None;self.requested.clear()
            if job is None or stopped.is_set():continue
            _,start,end=job
            try:
                raw=self.reader(start,end)
                profile=compile_base(raw['home_ex_ev'],raw['ac'],end)
                result=('ready',tuple(profile))
            except Exception as exc:
                # Missing or invalid source data is a failed attempt, never
                # substitute local samples, zeroes or a partial date. Do not
                # log HA entity names, payloads or credentials.
                self.log.warning('authoritative_profile_unavailable exception_type=%s',type(exc).__name__)
                result=('failed',None)
            with self.lock:
                if self.connected and self.key==job:self.result=result

def hourly(gateway,eid):
    if eid not in gateway.inputs or not eid.startswith('weather.'):raise PermissionError('weather')
    if gateway.state(eid)['attributes']['temperature_unit']!='°C':raise ValueError('temperature unit')
    response=gateway._request('POST','/services/weather/get_forecasts?return_response',
                              {'entity_id':eid,'type':'hourly'})
    return response['service_response'][eid]['forecast']

def acquire(gateway,roles,t):
    def read(role):
        if role not in roles:return []
        try:return hourly(gateway,roles[role])
        except (KeyError,TypeError,ValueError,OSError,RuntimeError):return []
    rows=read('bom')
    if weather(rows,t)[1] is None:
        # Fallback may inform cooling only.
        rows=rows+[r for r in read('fallback') if 15<=dt(stamp(r['datetime'])).hour<=22
                   and dt(stamp(r['datetime'])).date()==dt(t).date()]
    return rows

def phase(d,t,p,outside=None,issued=None,heat=False,cool=False):
    if t<d.get('last',t):raise ValueError('unordered meter')
    if t-d.get('last',t)>300:d.pop('since',None);d.pop('candidate',None)
    d['last']=t
    old=d.get('phase','Off')
    if p is not None and 0<=num(p)<.15 and (dt(t).hour,dt(t).minute)==(7,30):
        d.update(phase="Off",candidate="Off",changed=t,since=t)
        return "Off"
    if p is None or num(p)==.15:
        d.pop('candidate',None)
        return old
    if p<0:raise ValueError('meter')
    heating=old.startswith('Heating')
    high='Heating High' if heating else 'High'
    low='Heating Low' if heating else 'Low'
    target=old
    delay=600
    if p<.15:target='Off'
    elif old=='Off':
        winter=dt(t).month in (6,7,8)
        cold=issued is not None and 0<=t-issued<10800 and outside is not None and num(outside)<=(16 if winter else 14)
        target='Heating High' if heat or (not cool and cold) else 'High'
        delay=120
    elif p<(.85 if heating else 1.4):target=low
    elif p>=(1 if heating else 1.6):target=high
    if target!=d.get('candidate'):d.update(candidate=target,since=t)
    if p>.15:d['running']=t
    fallback=p<.15 and t-d.get('running',t)>=900
    if target!=old and (fallback or t-d['since']>=delay):
        d.update(phase=target,changed=t)
        if old=='Off':d['start']=t
    return d.get('phase','Off')

def windows(d,t,p,sustain):
    local=dt(t)
    dawn=local.replace(hour=7,minute=30,second=0,microsecond=0).timestamp()
    dusk=local.replace(hour=17,minute=0,second=0,microsecond=0).timestamp()
    out=[(dawn,dusk,2.5)] if sustain and t<dusk else []
    name=d.get('phase','Off')
    start=d.get('start',t)
    if name=='Off' or start<dawn<=t:return tuple(out)
    end=min(t+10800,dawn if t<dawn else float('inf'))
    heat=name.startswith('Heating')
    change=d.get('changed',t)
    high=name.endswith('High') or (name=='Heating' and t-start<1800)
    stop=min(end,start+5400 if not heat and t-start<3600 and change<=start+600 else t+1800) if high else t
    startup=min(start+5400,stop) if not heat and p is not None and p>.15 and abs(change-start)<=5 else t
    if startup>t:out.append((t,startup,3.))
    if stop>max(t,startup):out.append((max(t,startup),stop,1.1 if heat else 2.))
    while stop<end:
        b=min(end,(stop//1800+1)*1800)
        out.append((stop,b,.7 if heat or dt(stop).hour<8 or dt(stop).hour>=23 else 1.))
        stop=b
    return tuple(out)

class Local:
    def __init__(self,db,source,seed):
        self.db,self.s=db,source
        db.execute('CREATE TABLE IF NOT EXISTS forecast_state(id INTEGER PRIMARY KEY, data TEXT)')
        db.execute('CREATE TABLE IF NOT EXISTS samples(t INTEGER PRIMARY KEY, home REAL, ac REAL)')
        db.execute('CREATE TABLE IF NOT EXISTS climate(t INTEGER PRIMARY KEY, dew REAL,rh REAL,room REAL)')
        # First-install migration is one SQLite transaction: local preferences,
        # learned PV state, EV handover meter and receipt appear together. On
        # restart the already committed local row wins; no actuator authority
        # is sourced from helper state or overwritten by a new HA snapshot.
        from migration import commit_startup_migration
        commit_startup_migration(db,seed)
        self.d=json.loads(db.execute('SELECT data FROM forecast_state WHERE id=1').fetchone()[0])
        self.l=self.d['local']
        source.restore_forecast(self.l)
        self.ev=Session(**self.d['ev'])
        self.ev.pending=None
        self.d['ac'].pop('candidate',None)
        if self.l.get('profile_as_of'):self.profile()
        if 'evening' in self.d:source.inputs=replace(source.inputs,**self.d['evening'])
    def save(self):
        self.d['ev']=asdict(self.ev)
        encoded=json.dumps(self.d,allow_nan=False)
        # Runtime state is serialized frequently, including after read-only
        # passes. Do not dirty SQLite pages when the durable state is byte-for-
        # byte unchanged; changed safety, plan, or forecast state still commits.
        self.db.execute('UPDATE forecast_state SET data=? WHERE id=1 AND data IS NOT ?',(encoded,encoded))
        if not getattr(self,'batch',False):self.db.commit()
    def profile(self):
        a=self.l
        if len(a['profile_kw'])!=24 or min(map(num,a['profile_kw']))<0 or not a['profile_window_end']<=a['profile_as_of']<=self.s.clock():raise ValueError('profile')
        self.s.inputs=replace(self.s.inputs,load_profile_kw=tuple(a['profile_kw']),load_profile_as_of=a['profile_as_of'],
                load_profile_complete_days=7,load_profile_excludes_ev=True,load_profile_excludes_ac=True)
    def apply_profile_seed(self,raw):
        """Install one dated Recorder profile without replacing other state."""
        import hashlib
        from migration import validate_profile_seed
        validated=validate_profile_seed(raw)
        payload=json.loads(raw) if isinstance(raw,str) else raw
        canonical=json.dumps(payload,allow_nan=False,sort_keys=True,separators=(',',':'))
        digest=hashlib.sha256(canonical.encode()).hexdigest()
        self.db.execute('BEGIN IMMEDIATE')
        try:
            row=self.db.execute('SELECT data FROM forecast_state WHERE id=1').fetchone()
            if not row:raise ValueError('profile_seed app state missing')
            document=json.loads(row[0]);local=document.get('local')
            if not isinstance(local,dict):raise ValueError('profile_seed app state invalid')
            receipt=local.get('profile_seed_receipt')
            if receipt:
                if receipt.get('sha256')!=digest:raise ValueError('profile_seed was already consumed; different seed rejected')
                self.db.commit()
                return False
            validated=validate_profile_seed(raw,self.s.clock())
            if local.get('profile_as_of'):
                raise ValueError('profile_seed cannot replace an already dated profile')
            local.update({k:validated[k] for k in ('profile_kw','profile_window_end','profile_as_of')})
            local['profile_seed_receipt']={'sha256':digest,**validated['evidence']}
            self.db.execute('UPDATE forecast_state SET data=? WHERE id=1',
                            (json.dumps(document,allow_nan=False,sort_keys=True,separators=(',',':')),))
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise
        self.d.update(document)
        self.l=self.d['local']
        self.profile()
        return True
    def weather(self,roles):
        t=self.s.clock()
        rows=acquire(self.s.ha,roles,t)
        day=dt(t).date()-timedelta(days=int(dt(t).hour<9))
        prior=self.d.get('day')
        i=evening(self.s.inputs,t,rows,prior_day=day if prior==str(day) else None if prior is None else False,
                  **{k:self.l[k] for k in ('manual_heat','manual_cool','continuation')})
        self.d.update(day=str(day),evening={k:getattr(i,k) for k in ('ac_heating_expected','ac_cooling_expected','ac_intervals','ac_heating_weather_ok','ac_cooling_weather_ok')})
        self.s.inputs=i
        self.save()
    def pv(self,tick,ob,stats,remote_mode):
        t=self.s.clock()
        poll=stamp(self.s.cache['poll']['state'])
        if tick%300 or not 0<=t-tick<300 or not 0<poll<=t:raise ValueError('source clock')
        assessment=screen(self.s,tick,poll,ob,stats,remote_mode)
        self.d['assessment']=assessment
        for key,shade in [('raw',False),('shaded',True)]:
            old=self.l.get(key) or {}
            if old.get('t',0)>=tick:continue
            observation=dict(ob)
            if not shade:observation['k']=1
            self.l[key]=update(old,tick,poll,shade,self.l['adaptive'],observation,assessment,t)
        self.save()
    def sample(self,ac,meter,voltage=None,reported=None,outside=None,issued=None,sustain=False):
        """Record AC phase and forecast windows; EV ownership is native-meter only."""
        t=self.s.clock();d=self.d;i=self.s.inputs
        name=phase(d['ac'],t,ac,outside,issued,self.l['manual_heat'] and i.ac_heating_expected,
                   self.l['manual_cool'] and i.ac_cooling_expected)
        self.s.inputs=replace(i,ac_observed_phase=name,meter_windows=windows(d['ac'],t,ac,sustain))
        self.save()
        return False if getattr(self,'recorder_owned',False) else self.daily()

    def update_elevated(self,buckets,tick):
        """Apply the legacy appliance event detector to complete native samples."""
        from elevated import update
        old=self.l.get('elevated_event',{})
        state,intervals=update(old,buckets,self.l['profile_kw'],tick,self.s.settings.timezone_name)
        self.l['elevated_event']=state
        self.s.inputs=replace(self.s.inputs,elevated_loads=intervals)
        return state
    def daily(self):
        t=self.s.clock()
        now=dt(t)
        end=now.replace(hour=0,minute=0,second=0,microsecond=0)
        if now.hour<4 or self.l.get('profile_window_end',0)>=end.timestamp():return False
        first=(end-timedelta(days=7)).timestamp()
        if self.d.get('checked')==str(end.date()):return False
        self.d['checked']=str(end.date())
        rows=self.db.execute('SELECT CAST(t/3600 AS INTEGER)*3600,avg(home),avg(ac) FROM samples WHERE t>=? AND t<? GROUP BY 1 ORDER BY 1',(first,end.timestamp())).fetchall()
        if len(rows)!=(end.timestamp()-first)/3600:return False
        home,ac=([dict(start=dt(r[0]).isoformat(),mean=r[j]) for r in rows] for j in (1,2))
        profile=compile_base(home,ac,end.timestamp())
        self.l.update(profile_kw=profile,profile_as_of=t,profile_window_end=end.timestamp())
        self.profile()
        self.db.execute('DELETE FROM samples WHERE t<?',(first,))
        self.save()
        return True

    def bind(self,roles):
        required={'ac','energy','bom'}
        allowed=required|{'fallback','humidity','dew','room'}
        if not required<=set(roles) or set(roles)-allowed or not set(roles.values())<=self.s.ha.inputs:
            raise ValueError('private roles')
        self.roles=dict(roles)
        self.s.ids.update(roles)
    def review(self,**opts):
        # Called on the existing host clock, never from another subscription.
        t=self.s.clock()
        if dt(t).hour>=9 and self.d.get('weather_hour')!=int(t//3600):
            self.weather(self.roles)
            self.d['weather_hour']=int(t//3600)
        rows=dict(self.s.cache)
        for k in ('ac','energy'):
            r=rows.get(k)
            if r and not 0<=t-stamp(r.get('last_reported') or r['last_updated'])<300:rows[k]=None
        self.sensors(rows,**opts)
    def sensors(self,rows,**opts):
        """Current subscription cache, keyed by private role. No extra polling."""
        def get(k,u):
            r=rows.get(k)
            if not r:return None
            try:return value(r,u)
            except (KeyError,ValueError,TypeError):return None
        bom=rows.get('bom',{})
        if bom.get('attributes',{}).get('temperature_unit')=='°C':
            opts.update(outside=bom['attributes'].get('temperature'),issued=stamp(bom['last_updated']))
        self.sample(get('ac','kW'),get('energy','kWh'),**opts)
        t=self.s.clock()
        dew,rh,room=get('dew','°C'),get('humidity','%'),get('room','°C')
        # `t` is the native wall clock (float). SQLite INTEGER PRIMARY KEY is
        # an exact rowid alias and rejects a fractional REAL with
        # SQLITE_MISMATCH. Use integer epoch seconds for this second-resolution
        # diagnostic history; the higher-resolution telemetry table retains
        # its REAL timestamp and its own quality flags.
        self.db.execute('INSERT INTO climate VALUES(?,?,?,?) ON CONFLICT(t) DO UPDATE SET dew=excluded.dew,rh=excluded.rh,room=excluded.room WHERE climate.dew IS NOT excluded.dew OR climate.rh IS NOT excluded.rh OR climate.room IS NOT excluded.room',(int(t),dew,rh,room))
        # Keep the two-day reporting window; prune at startup and each UTC
        # hour, so physical retention is 48h plus at most the hourly cadence.
        # Runtime clears this marker when its transaction/savepoint rolls back.
        prune_hour=int(t//3600)
        if getattr(self,'climate_pruned_hour',None)!=prune_hour:
            self.db.execute('DELETE FROM climate WHERE t<?',(t-2*86400,))
            self.climate_pruned_hour=prune_hour
        if not getattr(self,'batch',False):self.db.commit()
        start=dt(t).replace(hour=17,minute=0,second=0,microsecond=0)
        if dt(t).hour*60+dt(t).minute<450:start-=timedelta(days=1)
        hour=t//3600*3600
        history=self.db.execute('SELECT CAST(t/3600 AS INTEGER)*3600,avg(dew),avg(rh),avg(room) FROM climate WHERE t>=? AND t<? GROUP BY 1 ORDER BY 1',(start.timestamp()-36000,hour))
        table='telemetry' if getattr(self,'native',False) else 'samples'
        powers=[x[0] for x in self.db.execute(f'SELECT avg(ac) FROM {table} WHERE t>=? AND t<? GROUP BY CAST(t/300 AS INTEGER)',(t//300*300-1800,t//300*300)) if x[0] is not None]
        i=self.s.inputs
        model=cooling(i,t,start,history,powers,get('ac','kW'),room,self.d['ac'])
        if model:
            startup=tuple(x for x in i.meter_windows if x[2] in (2.5,3.))
            self.s.inputs=replace(i,meter_windows=startup+model+i.meter_windows)

def cooling(i,t,start,history,powers,p,room,d):
    from math import log,exp,ceil
    high=i.ac_observed_phase=='High'
    seen=high or i.ac_observed_phase=='Low'
    planned=any(x[3]=='cooling' for x in i.ac_intervals)
    if i.ac_observed_phase.startswith('Heating') or not (planned or seen):return ()
    temps={}
    hour=t//3600*3600
    for u,dew,rh,indoor in history:
        if u==hour-3600 and indoor is not None and 5<indoor<45:room=indoor
        if dew is None or rh is None or not (0<rh<=100 and -60<dew<55):continue
        g=17.625*dew/(243.04+dew)-log(rh/100)
        temp=243.04*g/(17.625-g)
        if -40<temp<60:temps[u]=(temp,dew)
    if not temps:return ()
    temp,dew=temps[max(temps)]
    peak=max(x[0] for x in temps.values())
    slope=max(-1,min(1,(temp-temps.get(hour-10800,(temp,))[0])/3))
    recent=sum(powers)/len(powers) if len(powers)>=4 else p if p is not None and p>.15 else 2.4 if high else 1
    anchor=max(.18,min(2.9,recent))
    issue=t//300*300
    age=max(0,ceil((issue-d.get('start',t))/300))+1
    timer=(start+timedelta(days=1)).replace(hour=7,minute=30).timestamp()
    left=(timer-issue)/300
    idx=(issue-start.timestamp())/300
    out=[]
    for at in range(int(max(t//1800*1800,start.timestamp())),int(timer),1800):
        values=[]
        for x in range(at,at+1800,300):
            k=(x-issue)/300
            if k<0:continue
            if not planned and k>=36:values.append(0);continue
            h=k/12
            forecast=temp+slope*min(h,2)-.38*min(h,8)
            risk=1/(1+exp(-(.21*(forecast-25)+.2*(dew-18)+.12*(peak-30)+.42*((room if room is not None else 26)-25))))
            b=(.49 if idx+k<72 else .28)+.55*risk
            if seen:
                b+=(anchor-b)*exp(-h/(1.3 if high else 2.8))
                if high and age+k<=18:b=max(b,2.4)
            elif idx+k-max(0,idx)<18:b=max(b,2)
            if high or left<=18:b+=.25 if left<=18 else .2*exp(-h/6)
            values.append(min(3.5,b+.5*(.13+.45*risk)*min(1,left/72)**.55))
        if values:out.append((at,at+1800,round(sum(values)/len(values),3)))
    return tuple(out)

def screen(s,tick,poll,ob,stats,mode):
    def reject(reason):return dict(reason=reason,actual=-1)
    try:
        if (ob['t']!=tick-300 or ob['p']!=poll or ob['q']!=int(s.settings.pv_shading_enabled)
            or ob['u']!=int(s.settings.pv_adaptive_enabled) or dt(tick-300).date()!=dt(tick).date()):return reject('gap_or_reset')
        if not ob['v'] or not 0<=num(ob['k'])<=1:return reject('invalid_issue')
        if num(ob['w'])*ob['k']<500:return reject('low_forecast')
        if mode!='Remote EMS' or any(s.cache[k]['state']!=v for k,v in
            dict(running='Normal',grid='On Grid',remote='on',field='estimate').items()):return reject('plant_not_normal')
        for k in ('pv','soc'):
            r=stats[k]
            if (r['start']!=tick-300 or r['end']!=tick or
                not 0<=num(r['min'])<=num(r['mean'])<=num(r['max'])):return reject('invalid_stats')
        pv=s.cache['pv']
        if value(pv,'W')<0 or not 0<=s.clock()-stamp(pv['last_reported'])<=120 or r['max']>100:return reject('invalid_telemetry')
        if r['max']>=98:
            if ob.get('pc') not in (0,10):return reject('curtailment_policy_unknown')
            if ob['pc']==0:return reject('presumed_curtailment')
        return dict(reason='usable',actual=stats['pv']['mean'])
    except (TypeError,KeyError,ValueError):return reject('missing_or_invalid')
