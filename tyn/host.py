"""Read-only host adapter. Bindings and preferences belong in private App storage."""
from dataclasses import dataclass,replace
from datetime import datetime,time,timezone
from zoneinfo import ZoneInfo
from math import isfinite
from runtime_types import Plant,Signal
from forecaster import ForecastSettings
from bridge import raw_pair,HostForecast,iso

ROLES='pv load soc remote grid running alarms backup buy fit api poll field today tomorrow third'.split()

def number(x):
    if isinstance(x,bool): raise ValueError('boolean measurement')
    n=float(x)
    if not isfinite(n): raise ValueError('nonfinite')
    return n

def stamp(x):
    d=datetime.fromisoformat(x)
    if d.utcoffset() is None: raise ValueError('offset required')
    return d.timestamp()

def value(row,unit):
    if row['attributes']['unit_of_measurement']!=unit: raise ValueError('unit')
    return number(row['state'])

def pending_pair(now,buy,fit):
    """Fresh current-slot legs awaiting a complete confirmation; never trading authority."""
    slot=int(now//300)*300
    def leg(event):
        attrs=event['attributes']
        if attrs['data_source']!='polling' or attrs['estimate'] not in (True,False):raise ValueError
        if stamp(attrs['start_time'])!=slot or stamp(attrs['end_time'])!=slot+300:raise ValueError
        issued=stamp(event['last_updated']); amount=number(event['state'])
        if not 0<=now-issued<420:raise ValueError
        return amount,issued,attrs['estimate']
    try:
        b,bt,be=leg(buy);f,ft,fe=leg(fit)
        if not (be or fe) or f>=b:raise ValueError
        return Signal(slot,0.,0.,confirmed=False,fault=False,polling=True,
                      issued=min(bt,ft),duration=300)
    except (KeyError,TypeError,ValueError,OverflowError,AttributeError):
        return None

@dataclass(frozen=True)
class Policy:
    blocks:tuple
    glide:bool
    cutoff:float
    negative:float
    spike:float
    def __post_init__(self):
        if (len(self.blocks)!=3 or len({m for m,v in self.blocks})!=3 or
            any(not 0<=m<1440 or not .02<=v<=.40 for m,v in self.blocks)
            or not 0<=self.cutoff<=1
            or not isfinite(self.negative) or not isfinite(self.spike)): raise ValueError('settings')
    def reserve(self,t,zone,backup):
        if not self.glide:return backup
        local=datetime.fromtimestamp(t,zone)
        return min(self.blocks,key=lambda b:(local.hour*60+local.minute-b[0])%1440)[1]

def migrate(states,keys):
    """One-time helper readback. Do not use these entity IDs for runtime decisions."""
    def get(k):return states[keys[k]]['state']
    def flag(k):return {'on':True,'off':False}[get(k)]
    def block(k):
        a=time.fromisoformat(get(k+'_start'))
        return (a.hour*60+a.minute,number(get(k+'_reserve'))/100)
    policy=Policy(tuple(block(k) for k in 'abc'),flag('glide'),number(get('cutoff'))/100,
                  number(get('negative')),number(get('spike')))
    plans=dict(ac_evening_continuation=flag('evening'),ac_heating_expected=flag('heating'),
               ac_cooling_expected=flag('cooling'),ev_plan_committed=flag('ev'))
    if plans['ev_plan_committed']:
        for k in ('start','end'):
            row=states[keys['ev_'+k]]
            local=datetime.fromisoformat(row['state'])
            if local.tzinfo is None:
                zone=ZoneInfo('Australia/Sydney')
                if local.replace(tzinfo=zone,fold=0).utcoffset()!=local.replace(tzinfo=zone,fold=1).utcoffset():
                    raise ValueError('ambiguous EV time')
                local=local.replace(tzinfo=zone)
            plans['ev_plan_'+k]=local.timestamp()
        plans['ev_plan_kw']=number(get('ev_kw'))
        if plans['ev_plan_end']<=plans['ev_plan_start'] or plans['ev_plan_kw']<=0:raise ValueError('EV plan')
    return policy,plans

def intervals(row,slot,confirmed):
    points=[(stamp(x['time']),number(x['value'])) for x in row['attributes']['forecast']]
    out=[(slot,slot+300,confirmed)]
    for (a,v),(b,_) in zip(points,points[1:]):
        if b<=a:raise ValueError('price ordering')
        if b<=slot+300 or b-a>1800:continue
        out.append((max(a,slot+300),b,v))
    return tuple(out)

class Source:
    def __init__(self,supervisor,bindings,policy,inputs,clock,settings=ForecastSettings()):
        if set(bindings)!=set(ROLES) or len(set(bindings.values()))!=len(ROLES):raise ValueError('binding roles')
        self.ha,self.ids,self.policy,self.inputs,self.clock,self.settings=supervisor,dict(bindings),policy,inputs,clock,settings
        self.zone=ZoneInfo(settings.timezone_name)
        self.cache={}
        self.confirmed=None
        self.local_learning=None
        # Last-leg event timestamps are diagnostic only. They never extend a
        # telemetry lease or authorize a dispatch.
        self._price_leg_events={}
        self._confirmed_trace_signature=None
        self.timing={"confirmed_pair":None}
    def _soc_clock(self):
        """Return the real SOC timestamp plus the evidence lease used to qualify it.

        The battery-power proxy never rewrites the SOC timestamp. It only keeps
        an otherwise valid, available SOC usable while the same-plant measured
        battery-power entity itself has a recent HA report.
        """
        row=self.cache.get('soc')
        try:
            current=value(row,'%')
            state_at=stamp(row.get('last_reported') or row['last_updated'])
            if state_at>self.clock() or not 0<=current<=100:raise ValueError
        except (KeyError,TypeError,ValueError,OverflowError):return None,None,'ha_state',None
        age=self.clock()-state_at
        if age<0:return None,age,'ha_state',None
        if age<120:return state_at,age,'ha_state',state_at+120.
        power=self.cache.get('battery_power')
        try:
            watts=value(power,'W')
            power_at=stamp(power.get('last_reported') or power['last_updated'])
            power_age=self.clock()-power_at
            if power_at>self.clock() or not -50000<=watts<=50000 or not 0<=power_age<120:
                raise ValueError('battery power proxy')
        except (KeyError,TypeError,ValueError,OverflowError):
            return None,age,'battery_power_proxy',None
        return state_at,age,'battery_power_proxy',power_at+120.
    def restore_forecast(self,local):
        """Restore preferences, never an undated profile or historical active-session latch."""
        self.local_learning=local
        self.settings=replace(self.settings,pv_shading_enabled=local['shade'],pv_adaptive_enabled=local['adaptive'])
    def recalibrate(self,home,ac,end):
        from migration import compile_base
        if end>self.clock():raise ValueError('unfinished week')
        profile=compile_base(home,ac,end)
        self.inputs=replace(self.inputs,load_profile_kw=profile,load_profile_as_of=end,
            load_profile_complete_days=7,load_profile_excludes_ev=True,load_profile_excludes_ac=True)
    def assess_evening(self,rows,**preferences):
        from migration import evening
        self.inputs=evening(self.inputs,self.clock(),rows,**preferences)
    def sample_session(self,session,ac_kw,voltage,reported,meter=None):
        t=self.clock()
        q=self.telemetry_status()
        # EV/session observation is owned by its actual load and AC inputs;
        # battery SOC is irrelevant to passive EV metering and notifications.
        # Fresh AC is needed to distinguish an EV start from AC consumption.
        # Once a session is active, a fresh total-load measurement is enough to
        # confirm its legacy 5.5 kW / 60 s stop condition when AC telemetry is
        # temporarily unavailable. Never use a stale AC value for either path.
        if self.local_learning is None or not q['load']['dispatch_fresh']:
            session.pending=None
            return None
        ac_fresh=q['ac']['dispatch_fresh']
        if not ac_fresh and not session.active:
            session.pending=None
            return None
        if not ac_fresh:
            ac_kw=None
        total=value(self.cache['load'],'W')/1000
        self.inputs=session.sample(self.inputs,t,total,ac_kw,self.local_learning['charger_a'],
            self.local_learning['factor'],voltage,reported,meter)
    def run(self,notify,stop):
        """One blocking subscriber. Stop.wait returns true on shutdown."""
        while not stop.is_set():
            try:self.listen(notify)
            except (OSError,EOFError,TimeoutError,RuntimeError,ValueError,KeyError):pass
            if stop.wait(15):return
    def listen(self,notify):
        inverse={v:k for k,v in self.ids.items()}
        def initial():
            self.cache={k:self.ha.state(v) for k,v in self.ids.items()}
            notify()
        try:
            for eid,row in self.ha.events(initial,True):
                if eid not in inverse:continue
                k=inverse[eid]
                old=self.cache.get(k)
                if row and row.get('entity_id')!=eid:row=None
                if row and any(stamp(row.get(field) or row['last_updated'])>self.clock()
                               for field in ('last_updated','last_reported')):continue
                if row and old and stamp(row['last_updated'])<stamp(old['last_updated']):continue
                if k in ('buy','fit'):
                    if row:
                        self._price_leg_events[k]={'source_updated_at':row.get('last_updated'),
                                                   'received_at':self.clock()}
                    else:self._price_leg_events.pop(k,None)
                self.cache={**self.cache,k:row}
                notify()
        finally:
            self.cache={}
            self.confirmed=None
            notify()
    def _prices(self,r,t):
        try:
            if r['api']['state']!='OK':raise ValueError
            for k in ('buy','fit'):value(r[k],'$/kWh')
            current=raw_pair(t,r['buy'],r['fit'])
            if current.confirmed:
                signature=(current.slot,current.buy,current.fit,current.issued)
                if signature!=self._confirmed_trace_signature:
                    event_times=[]
                    for role in ('buy','fit'):
                        event=self._price_leg_events.get(role,{})
                        source_time=(r.get(role) or {}).get('last_updated')
                        if source_time and event.get('source_updated_at')==source_time:
                            event_times.append(float(event['received_at']))
                    pair_event=max(event_times) if len(event_times)==2 else None
                    stamp_iso=lambda x:datetime.fromtimestamp(float(x),timezone.utc).isoformat() if x is not None else None
                    self.timing['confirmed_pair']={
                        'interval_start':stamp_iso(current.slot),
                        'latest_leg_issue_at':stamp_iso(current.issued),
                        'last_leg_received_at':stamp_iso(pair_event),
                        'pair_observed_at':stamp_iso(t),
                        'event_pair_complete':pair_event is not None,
                    }
                    self._confirmed_trace_signature=signature
                self.confirmed=current
                return current
            pending=pending_pair(t,r['buy'],r['fit'])
            if pending is not None:
                # Revoke the old interval immediately. This state contains no
                # usable price values and can never authorize a trade.
                self.confirmed=None
                return pending
            saved=self.confirmed
            slot=int(t//300)*300
            if not saved or saved.slot!=slot or not 0<=t-saved.issued<420:raise ValueError
            early=False
            for k,prior in [('buy',saved.buy),('fit',saved.fit)]:
                x=r[k];attrs=x['attributes']
                if attrs['data_source']!='polling' or not 0<=t-stamp(x['last_updated'])<420:raise ValueError
                a,b=stamp(attrs['start_time']),stamp(attrs['end_time'])
                if a==slot+300 and b==slot+600 and attrs['estimate'] is True:early=True
                elif not (a==slot and b==slot+300 and attrs['estimate'] is False and number(x['state'])==prior):raise ValueError
            if early:return saved
            raise ValueError
        except (TypeError,KeyError,ValueError,OverflowError):
            self.confirmed=None
            return Signal(int(t//300)*300,0.,0.,confirmed=False,fault=True)
    def telemetry_status(self):
        """Inspect cached HA values without granting them dispatch authority.

        A state-change timestamp is evidence of the last HA state write, not a
        device heartbeat. Keep raw, schema-checked values available for the UI
        while exposing the age and the existing role-specific freshness gate.
        """
        now=self.clock()
        specs={'pv':('W',120.,lambda x:x>=0),
               'load':('W',120.,lambda x:x>=0),
               'soc':('%',120.,lambda x:0<=x<=100),
               'battery_power':('W',120.,lambda x:-50000<=x<=50000),
               'ac':('kW',300.,lambda x:x>=0),
               'backup':('%',None,lambda x:0<=x<=100)}
        out={}
        for role,(unit,limit,check) in specs.items():
            row=self.cache.get(role)
            item={'status':'unavailable','value':None,'unit':unit,
                  'age_seconds':None,'source_time':None,'dispatch_fresh':False}
            if not isinstance(row,dict) or not row:
                out[role]=item;continue
            try:
                raw=value(row,unit)
                ts=stamp(row.get('last_reported') or row['last_updated'])
                age=now-ts
                if not check(raw) or ts>now:raise ValueError
                source_kind='ha_state'
                if role=='soc':
                    live_at,live_age,source_kind,lease_until=self._soc_clock()
                    fresh=live_at is not None
                    # Preserve the actual HA SOC timestamp and age in the UI;
                    # a separate fresh battery-power lease can qualify it.
                    item['qualification_age_seconds']=max(0.,now-ts)
                    if fresh and source_kind=='battery_power_proxy':
                        power=self.cache.get('battery_power',{})
                        try:item['proxy_evidence_age_seconds']=max(0.,now-stamp(power.get('last_reported') or power['last_updated']))
                        except (KeyError,TypeError,ValueError):item['proxy_evidence_age_seconds']=None
                    item['lease_until']=iso(lease_until) if fresh else None
                else:fresh=limit is None or 0<=age<limit
                item.update(status='fresh' if fresh else 'stale',value=raw,
                            age_seconds=max(0.,age),source_time=row.get('last_reported') or row['last_updated'],
                            dispatch_fresh=fresh,freshness_source=source_kind)
            except (KeyError,TypeError,ValueError,OverflowError):
                item['status']='invalid'
            out[role]=item
        for role,accepted in (('grid',{'On Grid','Off Grid (auto)','Off Grid (manual)'}),
                              ('remote',{'on','off'}),('running',{'Normal'}),
                              ('alarms',{'No Alarm'})):
            row=self.cache.get(role)
            state=row.get('state') if isinstance(row,dict) else None
            out[role]={'status':'valid' if state in accepted else ('unavailable' if state is None else 'invalid'),
                       'value':state,'unit':None,'age_seconds':None,'source_time':None,
                       'dispatch_fresh':state in accepted}
            if isinstance(row,dict):
                raw=row.get('last_reported') or row.get('last_updated')
                if raw:
                    try:
                        ts=stamp(raw);age=now-ts
                        out[role].update(age_seconds=max(0.,age) if ts<=now else None,
                                         source_time=raw)
                    except (TypeError,ValueError,OverflowError):pass
        return out
    def observe(self):
        t=self.clock()
        r=self.cache
        p=self.policy
        signal=self._prices(r,t)
        try:
            soc_observed,_,soc_source,soc_lease_until=self._soc_clock()
            if soc_observed is None:raise ValueError('SOC liveness')
            # SOC is the pivotal current Vo observation. Current PV/load/AC
            # reports feed their owned adjustors and telemetry; their absence
            # does not erase a valid SOC, grid state, or forecast horizon.
            if soc_observed>t or soc_lease_until is None or t>=soc_lease_until:raise ValueError('SOC freshness')
            # `obs` remains the actual HA SOC state timestamp. If it is old,
            # the separate lease field records whether power evidence qualifies it.
            obs=soc_observed
            soc=value(r['soc'],'%')/100
            backup=value(r['backup'],'%')/100
            if not 0<=backup<=1 or not 0<=soc<=1:raise ValueError
            grid={'On Grid':'on','Off Grid (auto)':'off','Off Grid (manual)':'off'}.get(r['grid']['state'],'unknown')
            floor=p.reserve(t,self.zone,backup)
            cutoff=round(min(1.,floor+.10),3)
            if not .02<=floor<=.40:raise ValueError
            return Plant(obs,soc,floor,p.cutoff,signal,
                remote=r['remote']['state']=='on',grid=grid,glide_enabled=p.glide,
                healthy=r['running']['state']=='Normal' and r['alarms']['state']=='No Alarm',
                negative=p.negative,spike=p.spike,spike_floor=cutoff,
                spike_authorised=p.glide and backup>=max(.047,floor-.0025),
                spike_headroom_kwh=round(max(0.,soc-cutoff)*32.24,2),
                soc_source=soc_source,soc_lease_until=soc_lease_until)
        except (KeyError,TypeError,ValueError,OverflowError):
            return Plant(t,0.,0.,p.cutoff,signal,ready=False,remote=False,grid='unknown',healthy=False,schedule_valid=False)
    def role_freshness_deadlines(self):
        """Absolute source deadlines already used by the native input contract."""
        out={}
        for role in ('soc',):
            observed,_,kind,lease_until=self._soc_clock()
            if observed is None:out[role]=None
            else:out[role]=lease_until
        signal=self._prices(self.cache,self.clock())
        if signal.confirmed and signal.issued is not None:
            out['price']=signal.issued+420.0
            out['price_interval']=signal.slot+signal.duration
        else:
            out['price']=None;out['price_interval']=None
        return tuple(sorted(out.items()))
    def snapshot(self,slot,*,require_confirmed_price=True):
        try:return self._snapshot(slot,require_confirmed_price=require_confirmed_price)
        except (KeyError,ValueError,TypeError,OverflowError,IndexError):return None
    def physical_snapshot(self,slot):
        """Build Vo's physical forecast without granting Amber/Va authority."""
        return self.snapshot(slot,require_confirmed_price=False)
    def amber_horizon_on_grid(self,rows,signal):
        """Read latest paired Amber inputs onto an already-built Vo grid.

        This does not call the physical forecast provider. Va receives current
        market inputs while the precomputed Vo rows and plan remain untouched.
        A row without both latest price legs stays unavailable; coverage is
        never extended or extrapolated.
        """
        buy=self.cache.get('buy');fit=self.cache.get('fit')
        if not buy or not fit:return ()
        slot=int(signal.slot)
        imports=intervals(buy,slot,signal.buy if signal.confirmed else None)
        exports=intervals(fit,slot,signal.fit if signal.confirmed else None)
        out=[]
        for row in rows:
            start=stamp(row['start'])
            imp=next((v for a,b,v in imports if a<=start<b),None)
            exp=next((v for a,b,v in exports if a<=start<b),None)
            if imp is None or exp is None:continue
            end=start+float(row['duration_hours'])*3600
            out.append({'start':row['start'],
                'end':datetime.fromtimestamp(end,timezone.utc).isoformat(),
                'import_aud_kwh':imp,'export_aud_kwh':exp})
        return tuple(out)
    def _snapshot(self,slot,*,require_confirmed_price=True):
        r=self.cache
        t=self.clock()
        p=self.observe()
        a=p.signal
        if (not p.soc_fresh(t) or
            (require_confirmed_price and
             (not a.confirmed or a.fault or a.slot!=slot))):return None
        if r['field']['state']!='estimate':return None
        issue=stamp(r['poll']['state'])
        # Solcast is best-effort and may retain a valid multi-day P50 horizon
        # through overnight API polling gaps. Reject future/unset issue times,
        # then let source integrity and the required horizon coverage decide.
        if not 0<issue<=t:return None
        points={}
        for k in ('today','tomorrow','third'):
            day=r[k]
            # Solcast is an optional source per required physical horizon.
            # A malformed/missing later day cannot erase already valid points;
            # the contiguous bridge below stops at the first real gap.
            if day.get('state') in ('unknown','unavailable') or day.get('attributes',{}).get('dataCorrect') is not True:continue
            for x in day.get('attributes',{}).get('detailedForecast',()):
                ts=stamp(x['period_start'])+900
                kw=number(x['pv_estimate'])
                if kw<0 or ts in points:return None
                points[ts]=kw
        times=sorted(points)
        if not times or times[0]>slot+900:return None
        contiguous=[times[0]]
        for prior_at,next_at in zip(times,times[1:]):
            if next_at-prior_at!=1800:break
            contiguous.append(next_at)
        points={x:points[x] for x in contiguous}
        times=contiguous
        quality=self.telemetry_status()
        load=(quality['load']['value']/1000 if quality['load']['status']=='fresh' else None)
        pv_status=self.telemetry_status()['pv']
        # Only a fresh, validated direct PV report enters the measurement
        # field. The forecast points remain the planning source when direct
        # PV is missing/stationary; None is explicit and is never a zero.
        measured_pv=(pv_status['value']/1000 if pv_status['status']=='fresh' else None)
        current_price_valid=(a.confirmed and not a.fault and a.slot==slot and
                             a.duration==300 and a.issued is not None and 0<=t-a.issued<420)
        import_intervals=intervals(r['buy'],slot,a.buy if current_price_valid else None)
        export_intervals=intervals(r['fit'],slot,a.fit if current_price_valid else None)
        if not current_price_valid:
            # Future price vintages remain useful to the independent physical
            # forecast, but the current unconfirmed interval is explicitly absent.
            import_intervals=((slot,slot+300,None),)+import_intervals[1:]
            export_intervals=((slot,slot+300,None),)+export_intervals[1:]
        i=replace(self.inputs,observed_at=p.observed,soc=p.soc,
            observation_valid_until=p.soc_valid_until(),pv_net_ac_kw=measured_pv,
            raw_pv_points=tuple(sorted(points.items())),pv_issued_at=issue,pv_forecast_valid_until=times[-1]+900,
            ev_total_load_kw=load,ev_ac_power_kw=(quality['ac']['value'] if quality['ac']['status']=='fresh' else 0.),
            ev_ac_available=quality['ac']['status']=='fresh',
            reserve_soc=p.floor,price_issued_at=(a.issued if current_price_valid else 0.),
            import_price_intervals=import_intervals,export_price_intervals=export_intervals)
        if self.local_learning is not None:
            from migration import learned
            i=learned(i,self.local_learning['shaded' if self.settings.pv_shading_enabled else 'raw'],t,self.settings.pv_shading_enabled)
        snap=HostForecast(i,self.clock,load,self.settings).snapshot(slot)
        meta=snap['forecast_metadata']
        meta['solcast_polled_at']=iso(issue)
        meta['pv_profile_generated_at']=iso(t)
        meta['pv_issued_at']=iso(issue)
        snap['measurements']['timestamp']=iso(p.observed)
        for row in snap['slots']:
            boundary=datetime.fromisoformat(row['start']).timestamp()
            row['reserve_soc']=self.policy.reserve(boundary,self.zone,p.floor)
        return snap
