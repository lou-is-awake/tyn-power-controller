"""Native provider adapter for the Home Assistant App composition root."""
from runtime import Peer,Runtime,READ,EXTRA,ROLES,eid,row,stamp,value,iso,example_inputs,dt
from executor import DispatchSettings
from transport import Supervisor,StateUnavailable
import json,signal,threading
import sqlite3

NATIVE=(set(ROLES+READ+EXTRA)-{'energy'})|{'voltage','grid_power','ev_power','ev_energy','soc_liveness'}
OPTIONAL_NATIVE={'fallback','dew','humidity','room','battery_power','grid_power','ev_power','ev_energy','soc_liveness'}
REQUIRED_NATIVE=NATIVE-OPTIONAL_NATIVE
DOMAINS={'bom':'weather','fallback':'weather','backup':'number','remote':'switch','field':'select'}
def mapping(ids):
    if not REQUIRED_NATIVE<=set(ids) or set(ids)-NATIVE or len(set(ids.values()))!=len(ids):
        raise ValueError('native roles')
    if bool({'ev_power','ev_energy'} & set(ids)) and not {'ev_power','ev_energy'}<=set(ids):
        raise ValueError('native EV power and cumulative energy must be configured together')
    for k,v in ids.items():
        if not v.startswith(DOMAINS.get(k,'sensor')+'.'):
            raise ValueError('native sources only')
    return dict(ids)

class Ingest(Peer):
    def __init__(self,t,ids,core):
        self.ids=mapping(ids)
        if core.gateway is not None or core.inputs!=set(ids.values()):raise PermissionError('input-only gateway required')
        self.core=core
        self.reverse={v:k for k,v in ids.items()}
        self.voltage={}
        # Dashboard-only metering is optional and read-only. It is kept out of
        # Runtime.Source/Vo/Va so adding a chart binding cannot change dispatch.
        self.grid_power={}
        self.ev_power={}
        self.ev_energy={}
        self.ev_configured={'ev_power','ev_energy'}<=set(ids)
        self.ev_power_current_available=False
        super().__init__(t,{eid(k):{} for k in ROLES+READ+EXTRA+['ev_power','ev_energy','soc_liveness']})
    def attach(self,db):
        self.db=db
        db.execute('CREATE TABLE IF NOT EXISTS telemetry(t REAL PRIMARY KEY,home REAL,ac REAL,pv REAL,soc REAL,ev REAL)')
        # Quality is stored per quantity so missing/stationary PV cannot block
        # valid SOC/load collection, and a valid home/AC bucket cannot stand in
        # for a stale PV learning observation. Rows from the previous schema
        # were written only after the former all-input gate passed.
        db.execute('CREATE TABLE IF NOT EXISTS telemetry_quality(t REAL PRIMARY KEY,home INTEGER NOT NULL,ac INTEGER NOT NULL,pv INTEGER NOT NULL,soc INTEGER NOT NULL,ev INTEGER NOT NULL)')
        db.execute('INSERT OR IGNORE INTO telemetry_quality SELECT t,home IS NOT NULL,ac IS NOT NULL,pv IS NOT NULL,soc IS NOT NULL,ev IS NOT NULL FROM telemetry')
        # Chart history uses already-ingested HA reports. It records only
        # source timestamps that were fresh at receipt and never fills gaps.
        db.execute('CREATE TABLE IF NOT EXISTS chart_samples(role TEXT NOT NULL,source_at REAL NOT NULL,value REAL NOT NULL,PRIMARY KEY(role,source_at))')
        db.execute('CREATE INDEX IF NOT EXISTS chart_samples_time ON chart_samples(source_at)')
        # A confirmed current Amber pair is already present in the source
        # cache; retain one bounded interval row so the dashboard can show
        # observed prices before NOW without adding a Home Assistant read.
        db.execute('CREATE TABLE IF NOT EXISTS chart_prices(slot REAL PRIMARY KEY,start_at REAL NOT NULL,end_at REAL NOT NULL,buy REAL NOT NULL,fit REAL NOT NULL,source_at REAL NOT NULL)')
        db.execute('CREATE INDEX IF NOT EXISTS chart_prices_time ON chart_prices(start_at,end_at)')
        # Native cumulative energy is the sole live session meter.
        self.pruned=None
        self.chart_pruned=None
        # High-rate grid state changes are accumulated in memory and written
        # as time-weighted one-minute samples inside the regular observation
        # transaction. Display telemetry must not open/commit a SQLite
        # transaction for every HA state_changed event.
        self.grid_chart_events=[]
        self.grid_chart_cursor_at=None
        self.grid_chart_cursor_value=None
        self.grid_chart_cursor_until=None
        self.grid_chart_buckets={}
        self.checked=False
        db.commit()
    def gap(self,t):
        self.db.execute('INSERT INTO telemetry(t) VALUES(?) ON CONFLICT(t) DO UPDATE SET home=NULL,ac=NULL,pv=NULL,soc=NULL,ev=NULL '
            'WHERE telemetry.home IS NOT NULL OR telemetry.ac IS NOT NULL OR telemetry.pv IS NOT NULL OR telemetry.soc IS NOT NULL OR telemetry.ev IS NOT NULL',(t,))
        self.db.execute('INSERT INTO telemetry_quality VALUES(?,?,?,?,?,?) ON CONFLICT(t) DO UPDATE SET home=0,ac=0,pv=0,soc=0,ev=0 '
            'WHERE telemetry_quality.home<>0 OR telemetry_quality.ac<>0 OR telemetry_quality.pv<>0 OR telemetry_quality.soc<>0 OR telemetry_quality.ev<>0',(t,0,0,0,0,0))
        self.grid_chart_events.clear()
        self.grid_chart_cursor_at=None
        self.grid_chart_cursor_value=None
        self.grid_chart_cursor_until=None
        self.grid_chart_buckets.clear()
        # A transport gap is not a zero-valued measurement. The chart will
        # show an actual-data gap until a fresh source report arrives.
        self.db.commit()
    def prepare(self,app):
        t=self.t
        r=app.source.cache
        quality=app.source.telemetry_status()
        self._native_ev_observation(app,r)
        self.checked=True
        try:return dict(voltage=value(self.voltage,'V'),reported=stamp(self.voltage.get('last_reported') or self.voltage['last_updated']))
        except (ValueError,KeyError,TypeError):return {}
    @staticmethod
    def _measurement(row,units):
        if not row or str(row.get('state','')).lower() in {'unknown','unavailable','none',''}:return None
        try:
            unit=row.get('attributes',{}).get('unit_of_measurement')
            n=float(row['state'])
            if not __import__('math').isfinite(n) or n<0:return None
            if unit not in units:return None
            return n*units[unit]
        except (KeyError,TypeError,ValueError,OverflowError):return None
    def _native_ev_observation(self,app,r):
        """Use native power and cumulative kWh, preserving held values and zero."""
        if not self.ev_configured:
            self.ev_power_current_available=False
            app.source.inputs=__import__('dataclasses').replace(app.source.inputs,
                ev_active=False,ev_power_kw=0.,ev_active_until=0.,
                ev_meter_energy_kwh=None,ev_session_energy_start_kwh=None)
            app.d['energy']=None
            app.d['ev_measurement_status']='unavailable: native EV meter not configured'
            return
        power=self._measurement(r.get('ev_power'),{'W':.001,'kW':1.})
        energy=self._measurement(r.get('ev_energy'),{'Wh':.001,'kWh':1.})
        try:energy_at=stamp(r['ev_energy'].get('last_reported') or r['ev_energy']['last_updated'])
        except (KeyError,TypeError,ValueError,OverflowError):energy_at=None
        state=app.d.setdefault('native_ev',{})
        if power is None:
            self.ev_power_current_available=False
            # Unavailable is not zero. Preserve only the last confirmed session
            # within its original bounded forecast lease; never extend it here.
            active=bool(state.get('active') and self.t<float(state.get('last_valid_at',0))+1800)
            last_power=float(state.get('last_power_kw',0.)) if active else 0.
            app.source.inputs=__import__('dataclasses').replace(app.source.inputs,
                ev_active=active,ev_power_kw=last_power,
                ev_active_until=float(state.get('last_valid_at',0))+1800 if active else 0.,
                ev_meter_energy_kwh=None)
            app.d['ev_measurement_status']='unavailable: native EV power invalid'
            app.d['energy']=None
            return
        self.ev_power_current_available=True
        active=power>=.05
        was_initialized=bool(state.get('initialized'))
        was_active=bool(state.get('active'))
        prior_energy=state.get('last_energy_kwh')
        gap=bool(energy is not None and prior_energy is not None and energy<float(prior_energy)-1e-9)
        if gap:
            app.d['meter_gap']=True
            # The reset reading itself is the first known post-gap baseline.
            # Any energy accumulated before this reading is unrecoverable, so
            # the session remains explicitly partial.
            state['baseline']=energy
            state['partial']=True

        def finish_session(kwh,complete):
            start=float(state.get('start',self.t))
            stop=float(state.get('stop_at',self.t))
            state.update(pending_final=False,last_session_energy_kwh=kwh,
                         last_session_complete=bool(complete),stop_at=None)
            app.d['events'].append(dict(kind='stop',at=self.t,start=start,
                kwh=kwh,elapsed=max(0.,stop-start),complete=bool(complete)))
            app.d['events']=app.d['events'][-32:]

        if active:
            if not was_active:
                state.update(active=True,start=self.t,baseline=energy if not gap else None,
                    partial=bool(gap),pending_final=False,last_session_energy_kwh=None,
                    last_session_complete=False,stop_at=None)
                if was_initialized:
                    app.d['events'].append(dict(kind='start',at=self.t,start=self.t,kwh=0.,elapsed=0.))
                    app.d['events']=app.d['events'][-32:]
            elif state.get('baseline') is None and energy is not None and not gap:
                # A valid reading after an unavailable/reset gap starts a
                # partial interval; pre-gap energy is never reconstructed.
                state['baseline']=energy
                state['partial']=True
        elif was_active:
            state.update(active=False,stop_at=self.t)
            final_reported=(energy_at is not None and energy_at>=self.t)
            if energy is not None and final_reported and not gap and state.get('baseline') is not None:
                finish_session(max(0.,energy-float(state['baseline'])),not bool(state.get('partial')))
            else:
                # Power may reach zero before the independent cumulative meter
                # publishes its final increment. Wait briefly for that report.
                state.update(pending_final=True,pending_final_deadline=self.t+120.)
        elif state.get('pending_final'):
            final_reported=(energy_at is not None and energy_at>=float(state.get('stop_at',self.t)))
            if energy is not None and final_reported and not gap and state.get('baseline') is not None:
                finish_session(max(0.,energy-float(state['baseline'])),not bool(state.get('partial')))
            elif gap or self.t>=float(state.get('pending_final_deadline',self.t)):
                partial=(max(0.,energy-float(state['baseline']))
                         if energy is not None and not gap and state.get('baseline') is not None else None)
                finish_session(partial,False)
        if energy is not None:state['last_energy_kwh']=energy
        state.update(last_power_kw=power,last_valid_at=self.t,initialized=True)
        baseline=state.get('baseline')
        session_kwh=(max(0.,energy-float(baseline)) if state.get('active') and
                     energy is not None and baseline is not None and not gap else None)
        app.local.ev.active=bool(state.get('active'))
        if state.get('active'):
            app.local.ev.start=float(state.get('start',self.t))
            app.local.ev.baseline=baseline
        app.d['energy']=session_kwh if state.get('active') else state.get('last_session_energy_kwh')
        if energy is None:status='unavailable: cumulative EV energy invalid'
        elif state.get('pending_final'):status='final energy pending'
        elif state.get('active'):status='active partial' if state.get('partial') else 'active'
        elif state.get('last_session_complete') is False and state.get('last_session_energy_kwh') is not None:status='idle partial'
        else:status='idle'
        app.d['ev_measurement_status']=status
        app.source.inputs=__import__('dataclasses').replace(app.source.inputs,
            ev_active=active,ev_power_kw=power,ev_active_until=self.t+1800 if active else 0.,
            ev_session_started_at=float(state.get('start',0.)) if active else 0.,
            ev_session_energy_start_kwh=baseline,ev_meter_energy_kwh=energy)
    def record(self,app):
        r=app.source.cache
        t=self.t
        quality=app.source.telemetry_status()
        try:
            pair=app.source._prices(r,t)
            if pair.confirmed and not pair.fault and pair.duration>0:
                source_times=[stamp(r[k].get('last_reported') or r[k]['last_updated']) for k in ('buy','fit')]
                self.db.execute('INSERT INTO chart_prices(slot,start_at,end_at,buy,fit,source_at) VALUES(?,?,?,?,?,?) '
                    'ON CONFLICT(slot) DO UPDATE SET start_at=excluded.start_at,end_at=excluded.end_at,buy=excluded.buy,fit=excluded.fit,source_at=excluded.source_at '
                    'WHERE chart_prices.start_at IS NOT excluded.start_at OR chart_prices.end_at IS NOT excluded.end_at '
                    'OR chart_prices.buy IS NOT excluded.buy OR chart_prices.fit IS NOT excluded.fit OR chart_prices.source_at IS NOT excluded.source_at',
                    (float(pair.slot),float(pair.slot),float(pair.slot+pair.duration),float(pair.buy),float(pair.fit),max(source_times)))
        except (KeyError,TypeError,ValueError,OverflowError):
            # An unconfirmed, unavailable, or incoherent pair creates no
            # historical price mark. The absence remains a visible gap.
            pass
        for role in ('pv','load','soc','battery_power'):
            item=quality.get(role,{})
            if item.get('dispatch_fresh') and item.get('value') is not None and item.get('source_time'):
                try:
                    source_at=stamp(item['source_time'])
                    self.db.execute('INSERT OR IGNORE INTO chart_samples(role,source_at,value) VALUES(?,?,?)',
                        (role,source_at,float(item['value'])))
                except (KeyError,TypeError,ValueError,OverflowError):
                    pass
        self._persist_grid_chart_history(t)
        # Keep a small recent actual-history window in the app-owned database.
        # Pruning is daily, in this same normal transaction; it is never run
        # from the individual display-only grid event path.
        if self.chart_pruned!=t//86400:
            self.db.execute('DELETE FROM chart_samples WHERE source_at<?',(t-9*86400,))
            self.db.execute('DELETE FROM chart_prices WHERE end_at<?',(t-9*86400,))
            self.chart_pruned=t//86400
        def measured(role):
            item=quality[role]
            # Recorder/model history is a held-state aggregate, like HA's
            # recorder.get_statistics source. A valid unchanged state remains
            # part of that history even after the dispatch freshness window;
            # that must never grant live dispatch authority. Invalid or
            # unavailable values remain absent and fail the aggregate closed.
            return item['value'] if item['status'] in ('fresh','stale') else None
        load,ac,pv,soc=(measured(k) for k in ('load','ac','pv','soc'))
        ev=(app.source.inputs.ev_power_kw if self.ev_power_current_available and load is not None else None)
        if load is None:
            home=None
        elif ev is not None:
            home=max(0.,load/1000-ev)
        else:
            # Without a live EV meter, keep ordinary household learning alive.
            # Subtract only a committed EV plan whose contribution is known at
            # this exact sample; never drop every load bucket as unavailable.
            plan=app.source.inputs
            planned=(max(0.,float(plan.ev_plan_kw)) if plan.ev_plan_committed and
                     plan.ev_plan_start<=t<plan.ev_plan_end and
                     not (plan.ev_plan_expires_at and t>=plan.ev_plan_expires_at) else 0.)
            home=max(0.,load/1000-planned)
        self.db.execute('INSERT INTO telemetry VALUES(?,?,?,?,?,?) ON CONFLICT(t) DO UPDATE SET home=excluded.home,ac=excluded.ac,pv=excluded.pv,soc=excluded.soc,ev=excluded.ev '
            'WHERE telemetry.home IS NOT excluded.home OR telemetry.ac IS NOT excluded.ac OR telemetry.pv IS NOT excluded.pv OR telemetry.soc IS NOT excluded.soc OR telemetry.ev IS NOT excluded.ev',
            (t,home,ac,pv,soc,ev))
        self.db.execute('INSERT INTO telemetry_quality VALUES(?,?,?,?,?,?) ON CONFLICT(t) DO UPDATE SET home=excluded.home,ac=excluded.ac,pv=excluded.pv,soc=excluded.soc,ev=excluded.ev '
            'WHERE telemetry_quality.home IS NOT excluded.home OR telemetry_quality.ac IS NOT excluded.ac OR telemetry_quality.pv IS NOT excluded.pv OR telemetry_quality.soc IS NOT excluded.soc OR telemetry_quality.ev IS NOT excluded.ev',
            (t,int(home is not None),int(ac is not None),int(pv is not None),int(soc is not None),int(ev is not None)))
        if self.pruned!=t//86400:
            self.db.execute('DELETE FROM telemetry WHERE t<?',(t-9*86400,))
            self.db.execute('DELETE FROM telemetry_quality WHERE t<?',(t-9*86400,))
            self.pruned=t//86400
        # Runtime commits the entire observation.
    def _queue_grid_chart_sample(self,t):
        """Queue the latest signed chart-only report; perform no database I/O."""
        try:
            watts=value(self.grid_power,'W')
            source_at=stamp(self.grid_power.get('last_reported') or self.grid_power['last_updated'])
            if not (-50000<=watts<=50000 and 0<=float(t)-source_at<120):
                self.grid_chart_events.append((float(t),None))
                return
            if (self.grid_chart_events and self.grid_chart_events[-1][0]==source_at):return
            self.grid_chart_events.append((source_at,watts))
        except (KeyError,TypeError,ValueError,OverflowError):
            self.grid_chart_events.append((float(t),None))

    def _persist_grid_chart_history(self,t):
        """Coalesce changes into truthful sample-and-hold minute means.

        A report's value is held only until its 120-second freshness expiry.
        Incomplete minute buckets are omitted, leaving an honest chart gap.
        Completed means join the ordinary telemetry transaction and are
        pruned on the existing daily chart-history boundary.
        """
        end=float(t)
        events,self.grid_chart_events=self.grid_chart_events,[]
        for at,watts in sorted(events,key=lambda item:item[0]):
            at=float(at)
            if self.grid_chart_cursor_at is not None and at>=self.grid_chart_cursor_at:
                self._integrate_grid_chart_until(at)
            if self.grid_chart_cursor_at is not None and at<self.grid_chart_cursor_at:
                continue
            self.grid_chart_cursor_at=at
            self.grid_chart_cursor_value=watts
            self.grid_chart_cursor_until=at+120.0 if watts is not None else at
        if self.grid_chart_cursor_at is not None and end>=self.grid_chart_cursor_at:
            self._integrate_grid_chart_until(end)
        completed=[bucket for bucket in self.grid_chart_buckets if bucket+60.0<=end]
        for bucket in sorted(completed):
            weighted,covered=self.grid_chart_buckets.pop(bucket)
            if covered>=55.0:
                self.db.execute('INSERT OR IGNORE INTO chart_samples(role,source_at,value) VALUES(?,?,?)',
                    ('grid_power',bucket+30.0,weighted/covered))

    def _integrate_grid_chart_until(self,end):
        start=float(self.grid_chart_cursor_at)
        limit=min(float(end),float(self.grid_chart_cursor_until or start))
        watts=self.grid_chart_cursor_value
        while watts is not None and start<limit:
            bucket=(int(start)//60)*60
            stop=min(limit,bucket+60.0)
            weighted,covered=self.grid_chart_buckets.get(bucket,(0.0,0.0))
            duration=stop-start
            self.grid_chart_buckets[bucket]=(weighted+float(watts)*duration,covered+duration)
            start=stop
        self.grid_chart_cursor_at=float(end)
        if self.grid_chart_cursor_until is not None and end>=self.grid_chart_cursor_until:
            self.grid_chart_cursor_value=None
    def stats(self,period,start,end):
        width,cols={'hour':(3600,('home_ex_ev','ac')),'5minute':(300,('pv','soc'))}[period]
        if end>self.t or start%width or end%width or start>=end:raise ValueError('interval')
        offset=1 if period=='hour' else 3
        data={k:[] for k in cols}
        qcols=('COALESCE(q.home,telemetry.home IS NOT NULL) AS q1,COALESCE(q.ac,telemetry.ac IS NOT NULL) AS q2' if period=='hour' else 'COALESCE(q.pv,telemetry.pv IS NOT NULL) AS q1,COALESCE(q.soc,telemetry.soc IS NOT NULL) AS q2')
        rows=self.db.execute(f'SELECT telemetry.t,telemetry.home,telemetry.ac,telemetry.pv,telemetry.soc,telemetry.ev,{qcols} FROM telemetry LEFT JOIN telemetry_quality q USING(t) WHERE telemetry.t>=? AND telemetry.t<? ORDER BY telemetry.t',(start-300,end)).fetchall()
        if not rows or rows[0][0]>start or start-rows[0][0]>300:raise ValueError('missing settled interval boundary')
        index=0
        for a in range(int(start),int(end),width):
            while index+1<len(rows) and rows[index+1][0]<=a:index+=1
            current=rows[index]
            if current[0]>a or a-current[0]>300:raise ValueError('missing settled interval boundary')
            b=a+width
            totals=[0.,0.]
            low=[float('inf')]*2
            high=[-float('inf')]*2
            cursor=a
            while cursor<b:
                current=rows[index]
                next_time=rows[index+1][0] if index+1<len(rows) else b
                segment_end=min(b,next_time)
                length=segment_end-cursor
                if current[0]>cursor or not 0<length<=300:raise ValueError('gap')
                if current[6:8]!=(1,1):raise ValueError('unverified telemetry')
                vals=(current[1:3] if period=='hour' else current[3:5])
                for j,x in enumerate(vals):
                    if x is None:raise ValueError('missing telemetry')
                    totals[j]+=x*length
                    low[j]=min(low[j],x)
                    high[j]=max(high[j],x)
                cursor=segment_end
                if index+1<len(rows) and rows[index+1][0]<=cursor:index+=1
            for j,k in enumerate(cols):
                data[k].append(dict(start=iso(a),end=iso(b),mean=totals[j]/width,min=low[j],max=high[j]))
        return data
    def state(self,role):return self.states[role]
    def recorder_history(self,roles,start,end):
        """Read only a fixed subset of physically bound Recorder entities."""
        allowed={'pv','soc','power_now','poll','running','grid','remote','field','ems','alarms'}
        if not getattr(self.core,'history_enabled',False):raise PermissionError('history disabled')
        if (not isinstance(roles,(tuple,list)) or not roles or len(roles)>len(allowed) or
            len(set(roles))!=len(roles) or any(role not in allowed or role not in self.ids for role in roles)):
            raise PermissionError('history role binding')
        physical=[self.ids[role] for role in roles]
        rows=self.core.history(physical,start,end)
        return {role:rows.get(self.ids[role],[]) for role in roles}
    def grid_power_observation(self):
        state=self.grid_power
        item={'value_w':None,'age_seconds':None,'status':'unavailable','source_time':None}
        try:
            watts=value(state,'W')
            source_at=stamp(state.get('last_reported') or state['last_updated'])
            age=self.t-source_at
            if not -50000<=watts<=50000 or age<0:raise ValueError
            item.update(value_w=watts,age_seconds=age,status='fresh' if age<120 else 'stale',
                        source_time=state.get('last_reported') or state['last_updated'])
        except (KeyError,TypeError,ValueError,OverflowError):
            pass
        return item
    def elevated_buckets(self):
        """Return only complete aligned five-minute household/AC/EV buckets."""
        now=self.t
        end=int(now//300)*300
        start=end-50*60
        rows=self.db.execute('SELECT telemetry.t,telemetry.home,telemetry.ac,telemetry.ev,COALESCE(q.home,telemetry.home IS NOT NULL),COALESCE(q.ac,telemetry.ac IS NOT NULL),COALESCE(q.ev,telemetry.ev IS NOT NULL) FROM telemetry LEFT JOIN telemetry_quality q USING(t) WHERE telemetry.t>=? AND telemetry.t<? ORDER BY telemetry.t',(start-15,end)).fetchall()
        out=[]
        for a in range(start,end,300):
            points=[r for r in rows if a<=r[0]<a+300]
            if not points or points[0][0]>a+15 or points[-1][0]<a+285:continue
            if any(r[1] is None or r[2] is None or r[3] is None or r[4:7]!=(1,1,1) for r in points):continue
            if any(y[0]-x[0]>15 for x,y in zip(points,points[1:])):continue
            totals=[0.,0.]; duration=0.; ev_values=[]
            for j,row0 in enumerate(points):
                t,home,ac,ev=row0[:4]
                nxt=points[j+1][0] if j+1<len(points) else a+300
                width=nxt-t
                if width<=0 or width>15:break
                totals[0]+=home*width; totals[1]+=ac*width; duration+=width; ev_values.append(ev*1000)
            if duration!=300:continue
            out.append(dict(start=a,home_w=totals[0]/300*1000,ac_w=totals[1]/300*1000,
                            ev_min_w=min(ev_values),ev_max_w=max(ev_values)))
        return out
    def _request(self,method,path,data):
        k=data['entity_id']
        if k not in ('weather.bom','weather.fallback') or data!={'entity_id':k,'type':'hourly'}:raise PermissionError
        physical=self.ids[k.split('.')[1]]
        response=self.core._request(method,path,dict(data,entity_id=physical))
        return {'service_response':{k:response['service_response'][physical]}}
    def run(self,app,clock,stop_event=None):
        app.check_owner()
        if app.peer is not self or self.listeners or not app.stream.acquire(False):raise RuntimeError('owner')
        def ready():
            for k,v in self.ids.items():
                if stop_event is not None and stop_event.is_set():return
                # The subscription may reopen before an integration has
                # registered every entity after a Core restart. Absence remains
                # invalid input; later native events can populate it. Never
                # carry the old connection's value into a new authority lease.
                try:x=self.core.state(v)
                except StateUnavailable:x={}
                if k=='voltage':self.voltage=x
                elif k=='grid_power':self.grid_power=x or {}
                else:self.states[eid(k)]=x
            if stop_event is not None and stop_event.is_set():return
            self.t=clock()
            app.connect()
        try:
            for event in self.core.events(ready,True,idle=True):
                if app.closed or (stop_event is not None and stop_event.is_set()):return
                # A chart-only grid update is screened against the current
                # ingest clock before Runtime.step receives any planning
                # inputs. Define the clock before looking at the event so the
                # first event after subscription follows the same path.
                t=clock()
                changes=[]
                if event:
                    key,x=event
                    k=self.reverse[key]
                    if x and x.get('entity_id')!=key:x=None
                    if k=='grid_power':
                        # This display-only stream never becomes a Planner input
                        # and cannot trigger an economic command.
                        try:
                            if x and (Runtime.future_dated(x,t) or Runtime.regresses(x,self.grid_power,t)):
                                x=None
                            self.grid_power=x or {}
                            # Preserve display-only telemetry in memory. The
                            # regular observation transaction writes a
                            # time-weighted minute mean; this event does not
                            # open or commit SQLite and never calls Va.
                            with app.guard:self._queue_grid_chart_sample(t)
                        except sqlite3.Error:
                            try:self.db.rollback()
                            except sqlite3.Error:pass
                        except (KeyError,TypeError,ValueError,OverflowError):
                            self.grid_power={}
                    elif k=='voltage':
                        try:
                            if not app.regresses(x,self.voltage):self.voltage=x or {}
                        except (KeyError,TypeError,ValueError):self.voltage={}
                    else:changes.append((k,x))
                if t-self.t>15:
                    app.gap(self.t)
                    app.next=t
                    app.local.ev.pending=None
                    app.d['ac'].pop('candidate',None)
                try:app.step(t,changes)
                except RuntimeError:
                    # Shutdown can race one final event from the authorised
                    # WebSocket. Suppress only the known closed-owner race;
                    # an ownership fault while active remains visible.
                    if app.closed:return
                    raise
        finally:
            try:
                if app.online:app.disconnect()
            finally:app.stream.release()

def offline_host(t,settings,policy,inputs,path,endpoint,dispatch=None):
    """Only injected in-memory endpoints. Never read a Supervisor credential."""
    if type(endpoint) is not Endpoint:raise PermissionError('inert build')
    ids=mapping(settings['native'])
    seed=dict(settings['archived'])
    if not seed.get('profile_as_of'):
        from dataclasses import replace
        inputs=replace(inputs,load_profile_complete_days=0,load_profile_as_of=0)
    gateway=Supervisor({},ids.values(),http=endpoint.http,ws=lambda:endpoint,token='synthetic')
    return Runtime(Ingest(t,ids,gateway),policy,inputs,seed,path,dispatch=dispatch)

class Endpoint:
    """Synthetic REST and WebSocket server; no sockets or secrets."""
    def __init__(self,t,states):
        self.t=t
        self.states=states
        self.frames=[]
        self.calls=[]
        self.subscriptions=0
        self.keep_open=False
    def http(self,host,port,timeout):
        assert (host,port)==('supervisor',80)
        return self
    def request(self,method,path,body,headers):
        self.calls.append((method,path))
        if method=='GET' and path.startswith('/core/api/states/'):
            self.reply=self.states[path.split('/')[-1]]
        elif method=='POST' and path=='/core/api/services/weather/get_forecasts?return_response':
            self.reply={'service_response':{json.loads(body)['entity_id']:{'forecast':[]}}}
        else:raise PermissionError
    def getresponse(self):return self
    status=200
    def read(self,n):return json.dumps(self.reply).encode()
    def close(self):pass
    def __enter__(self):
        self.hello=[dict(type='auth_required')]
        return self
    def __exit__(self,*args):pass
    def send(self,data):
        msg=json.loads(data)
        if msg==dict(type='auth',access_token='synthetic'):self.hello.append(dict(type='auth_ok'))
        elif msg==dict(type='subscribe_events',id=1,event_type='state_changed'):
            self.subscriptions+=1
            self.hello.append(dict(type='result',id=1,success=True))
        else:raise PermissionError
    def recv(self,timeout):
        if self.hello:return json.dumps(self.hello.pop(0))
        if not self.frames:
            if self.keep_open:
                import time
                time.sleep(min(.05,timeout))
                raise TimeoutError
            raise EOFError
        self.t,key,x=self.frames.pop(0)
        if key is None:raise TimeoutError
        self.states[key]=x
        return json.dumps(dict(id=1,type='event',event=dict(event_type='state_changed',data=dict(entity_id=key,new_state=x))))

def synthetic_dispatch_settings():
    return DispatchSettings(32.24,16.8,19.2,12.0,12.0,10.0,.98,.98,.9934693877551021,91.4,.01)

def synthetic_snapshot(app, slot):
    """Complete fixture horizon with only synthetic values for qualification."""
    p=app.source.observe()
    start=int(slot//300)*300
    pattern=(2.0,0.0,0.0,2.0,2.0,0.0,0.0)
    rows=[dict(start=iso(start+i*300),duration_hours=5/60,pv_dc_kw=value,
               load_ac_kw=.4,reserve_soc=.15) for i,value in enumerate(pattern)]
    prices=[dict(start=iso(start+i*300),end=iso(start+(i+1)*300),
                  import_aud_kwh=.30,export_aud_kwh=.08) for i in range(len(rows))]
    return dict(as_of=iso(start),
        forecast_metadata=dict(pv_boundary='NET_AC',pv_measurement_boundary='NET_AC',
                               amber_intervals=prices),
        measurements=dict(soc=p.soc,load_ac_kw=.4,pv_dc_kw=2.0),slots=rows)

def fixture(t,path=':memory:',dispatch=None,synthetic_history=False,ev_meter=False,soc_liveness=False):
    demo,policy,inputs,seed=example_inputs(t)
    ids={k:DOMAINS.get(k,'sensor')+'.example_'+k for k in NATIVE
         if (ev_meter or k not in {'ev_power','ev_energy'}) and (soc_liveness or k!='soc_liveness')}
    states={v:dict(demo.states[eid(k)] if k in (ROLES+READ+EXTRA) else
                   row(t,100 if k=='soc_liveness' else 0 if k in ('grid_power','ev_power','ev_energy') else 230,
                       {'grid_power':'W','ev_power':'kW','ev_energy':'kWh','soc_liveness':'ms'}.get(k,'V')),
                   entity_id=v) for k,v in ids.items()}
    endpoint=Endpoint(t,states)
    local_midnight=dt(t).replace(hour=0,minute=0,second=0,microsecond=0).timestamp()
    profile_end=local_midnight if synthetic_history else int(t//86400-1)*86400
    seed.update(profile_kw=[.4]*24,profile_window_end=profile_end,profile_as_of=t-7200)
    # Synthetic daylight curve, used only by offline fixture qualification.
    for j,k in enumerate(('today','tomorrow','third')):
        points=[]
        for n in range(48):
            start=t-600+(j*48+n)*1800
            hour=dt(start+900).hour
            points.append(dict(period_start=iso(start),pv_estimate=2.5 if 7<=hour<18 else 0.0))
        states[eid(k)]=row(t,10,dataCorrect=True,detailedForecast=points)
        endpoint.states[ids[k]]=dict(states[eid(k)],entity_id=ids[k])
    app=offline_host(t,dict(native=ids,archived=seed),policy,inputs,path,endpoint,dispatch=dispatch)
    if synthetic_history:
        tick=int(t//300)*300
        poll=t-1800
        app.d['obs']=dict(t=tick-300,p=poll,w=2500,k=.97,q=int(app.source.settings.pv_shading_enabled),
                          u=int(app.source.settings.pv_adaptive_enabled),v=True,g=t,pc=10)
        for sample_t in range(tick-300,tick,15):
            app.j.db.execute('INSERT OR REPLACE INTO telemetry VALUES(?,?,?,?,?,?)',
                             (sample_t,.4,0.0,1200.0,70.0,0.0))
        app.j.db.commit()
    return endpoint,app

def main():
    import sys
    if sys.argv[1:]==['--inert']:
        stopped=threading.Event()
        for sig in (signal.SIGINT,signal.SIGTERM):signal.signal(sig,lambda *_:stopped.set())
        print('Disarmed. No HA connection.',flush=True)
        stopped.wait()
    elif sys.argv[1:]==['--fake']:
        t=int(stamp('2026-12-04T12:00:00+11:00'))
        import tempfile
        tmp=tempfile.TemporaryDirectory(prefix='tyn-fake-')
        fake,app=fixture(t,tmp.name+'/state.sqlite3',dispatch=synthetic_dispatch_settings(),synthetic_history=True)
        connect=app.connect
        def start_and_explicitly_arm():
            connect()
            app.ctrl.arm()
        app.connect=start_and_explicitly_arm
        app.source.snapshot=lambda slot:synthetic_snapshot(app,slot)
        fake.frames=[(t+15,app.peer.ids['pv'],dict(row(t+15,2000,'W'),entity_id=app.peer.ids['pv'])),
                     (t+16,app.peer.ids['load'],dict(row(t+16,400,'W'),entity_id=app.peer.ids['load'])),
                     (t+45,app.peer.ids['pv'],dict(row(t+45,2000,'W'),entity_id=app.peer.ids['pv'])),
                     (t+46,app.peer.ids['load'],dict(row(t+46,400,'W'),entity_id=app.peer.ids['load']))]
        try:app.peer.run(app,lambda:fake.t)
        except EOFError:pass
        finally:
            final_decision=app.ctrl.last_decision_snapshot()
            applied_readback=app.ctrl.readback_snapshot()
            app.stop();tmp.cleanup()
        print('subscriptions',fake.subscriptions,'wakes',app.count,'armed',app.ctrl.armed,
              'reason',app.ctrl.reason,'decision',final_decision,
              'readback_before_shutdown',applied_readback['fields'],
              'shutdown_mode',app.ctrl.dev.read('mode'),
              'shutdown_export',app.ctrl.dev.read('export'),
              'writes',app.ctrl.dev.log,'flags',app.errors)
    elif sys.argv[1:]==['--fake-ui']:
        from dashboard import make_server
        t=int(stamp('2026-12-04T12:00:00+11:00'))
        import tempfile
        tmp=tempfile.TemporaryDirectory(prefix='tyn-fake-')
        fake,app=fixture(t,tmp.name+'/state.sqlite3',dispatch=synthetic_dispatch_settings(),synthetic_history=True)
        app.source.snapshot=lambda slot:synthetic_snapshot(app,slot)
        fake.keep_open=True
        def run_fake_events():
            try:app.peer.run(app,lambda:fake.t)
            except (EOFError,ConnectionError,TimeoutError):pass
        event_worker=threading.Thread(target=run_fake_events,daemon=True)
        event_worker.start()
        server=make_server(app,'127.0.0.1',0)
        stopped=threading.Event()
        for sig in (signal.SIGINT,signal.SIGTERM):signal.signal(sig,lambda *_:stopped.set())
        worker=threading.Thread(target=server.serve_forever,daemon=True)
        worker.start()
        print(f'Fake Supervisor dashboard at http://127.0.0.1:{server.server_port} (one native Runtime, disarmed)',flush=True)
        try:stopped.wait()
        finally:
            server.shutdown();worker.join(timeout=5);server.server_close();fake.keep_open=False;event_worker.join(timeout=5);app.stop();tmp.cleanup()
    else:raise SystemExit('choose --inert, --fake, or --fake-ui')

if __name__=='__main__':main()
