"""Audited non-engine native I/O types extracted from the prior app. No decision or physical solver imports."""
from dataclasses import dataclass, asdict
from datetime import datetime
from typing import Protocol
import re, sqlite3, os, tempfile

SOC_FRESHNESS_SECONDS=120.0

@dataclass(frozen=True)
class Signal:
    slot:int
    buy:float
    fit:float
    confirmed:bool=True
    fault:bool=False
    polling:bool=True
    issued:float|None=None
    duration:int=300

@dataclass(frozen=True)
class Plant:
    observed:float
    soc:float
    floor:float
    cutoff:float
    signal:Signal
    ready:bool=True
    remote:bool=True
    grid:str='on'
    healthy:bool=True
    glide_enabled:bool=True
    schedule_valid:bool=True
    locked:bool=False
    release_requested:bool=False
    manual_until:float=0.
    manual:str="auto"
    recovery:bool=False
    spike_authorised:bool=False
    spike_kw:float=0.
    spike_headroom_kwh:float|None=None
    negative:float=-.01
    spike:float=1.
    spike_floor:float=.15
    soc_source:str='ha_state'
    soc_lease_until:float|None=None

    def soc_fresh(self,t):
        """Check authority lease without rewriting the source SOC timestamp."""
        if not self.ready or self.observed>t:return False
        until=self.soc_lease_until if self.soc_lease_until is not None else self.observed+SOC_FRESHNESS_SECONDS
        return self.observed<=t<until

    def soc_valid_until(self):
        return self.soc_lease_until if self.soc_lease_until is not None else self.observed+SOC_FRESHNESS_SECONDS

@dataclass(frozen=True)
class Target:
    mode:str='self'
    export:float=0.
    pcs:float=12.
    charge:float=16.8
    discharge:float=19.2

SAFE=Target()
RELEASE=Target(export=10.)
MODES={'self':'Maximum Self-consumption (Default)','sell':'Command Discharging (Output power from PV first)',
       'grid':'Command Charging (Consume power from the grid first)',
       'buy':'Command Charging (Consume power from the PV first)','standby':'Standby'}
LIMIT={'export':10.,'pcs':12.,'charge':16.8,'discharge':19.2}

def validate(k,v):
    if k=='mode':
        if v not in MODES: raise ValueError(k)
    elif k=='backup':
        if type(v) not in (float,int) or not 0<=v<=100: raise ValueError(k)
    elif k not in LIMIT or type(v) not in (int,float) or not 0<=v<=LIMIT[k]:
        raise ValueError(k)

class Gateway(Protocol):
    def read(self,k:str)->float|str: ...
    def write(self,k:str,v:float|str)->None: ...

class HA:
    """Injected authenticated Core API transport. Only fixed methods and paths."""
    def __init__(self,request,bindings,modes):
        if set(bindings)!=set(asdict(SAFE))|{'backup'} or len(set(bindings.values()))!=6:
            raise ValueError('bindings')
        for k,e in bindings.items():
            if not re.fullmatch(('select' if k=='mode' else 'number')+r'\.[a-z0-9_]+',e):
                raise ValueError(k)
        if set(modes)!=set(MODES) or len(set(modes.values()))!=5:
            raise ValueError('modes')
        self.request,self.ids,self.modes=request,dict(bindings),dict(modes)
    def read(self,k):
        r=self.request('GET','/states/'+self.ids[k],None)
        if k=='mode': return {v:key for key,v in self.modes.items()}[r['state']]
        if r['attributes']['unit_of_measurement']!=('%' if k=='backup' else 'kW'): raise ValueError('unit')
        x=float(r['state'])
        validate(k,x)
        return x
    def write(self,k,v):
        validate(k,v)
        data={'entity_id':self.ids[k]}
        if k=='mode':
            path='/services/select/select_option'
            data['option']=self.modes[v]
        else:
            path='/services/number/set_value'
            data['value']=v
        self.request('POST',path,data)

class Fake:
    def __init__(self):
        self.values=dict(asdict(SAFE),backup=15.)
        self.log=[]
    def read(self,k): return self.values[k]
    def write(self,k,v):
        validate(k,v)
        self.log.append((k,v))
        self.values[k]=v

class Journal:
    def __init__(self,path):
        self.path=path
        self.arm_deny_path=None if path==':memory:' else os.fspath(path)+'.operator-disarmed'
        self.db=sqlite3.connect(path,check_same_thread=False)
        self.db.execute('CREATE TABLE IF NOT EXISTS state (id INTEGER PRIMARY KEY, dirty INTEGER, phase TEXT)')
        self.db.execute("INSERT OR IGNORE INTO state VALUES(1,0,'idle')")
        self.db.execute('CREATE TABLE IF NOT EXISTS latch (id INTEGER PRIMARY KEY, reached INTEGER)')
        self.db.execute('INSERT OR IGNORE INTO latch VALUES(1,0)')
        # Durable operator preference only. This is not a device command or
        # execution authority; every process start still begins disarmed and
        # must complete SAFE plus the normal fresh executor gates.
        self.db.execute('CREATE TABLE IF NOT EXISTS operator_intent (id INTEGER PRIMARY KEY CHECK(id=1), arm_requested INTEGER NOT NULL CHECK(arm_requested IN (0,1)))')
        columns={row[1] for row in self.db.execute('PRAGMA table_info(operator_intent)')}
        if 'release_verified' not in columns:
            self.db.execute('ALTER TABLE operator_intent ADD COLUMN release_verified INTEGER NOT NULL DEFAULT 0 CHECK(release_verified IN (0,1))')
        self.db.execute('INSERT OR IGNORE INTO operator_intent(id,arm_requested,release_verified) VALUES(1,0,0)')
        self.db.commit()
    def latch(self,value=None):
        if value is not None:
            with self.db: self.db.execute('UPDATE latch SET reached=? WHERE reached IS NOT ?',(value,value))
        return bool(self.db.execute('SELECT reached FROM latch').fetchone()[0])
    def mark(self,dirty,phase):
        with self.db: self.db.execute('UPDATE state SET dirty=?, phase=? WHERE id=1 AND (dirty IS NOT ? OR phase IS NOT ?)',(dirty,phase,dirty,phase))
    def phase(self): return self.db.execute('SELECT phase FROM state').fetchone()[0]
    def dirty(self): return bool(self.db.execute('SELECT dirty FROM state').fetchone()[0])
    def arm_requested(self):
        if self.arm_deny_path is not None:
            try:os.stat(self.arm_deny_path)
            except FileNotFoundError:pass
            else:return False
        row=self.db.execute('SELECT arm_requested FROM operator_intent WHERE id=1').fetchone()
        if row is None or row[0] not in (0,1):raise ValueError('invalid durable operator intent')
        return bool(row[0])
    def disarm_released(self):
        if self.arm_deny_path is not None:
            try:
                with open(self.arm_deny_path,encoding='ascii') as f:marker=f.read(80)
            except FileNotFoundError:marker=None
            if marker is not None:return marker=='operator disarm released\n'
        row=self.db.execute('SELECT arm_requested,release_verified FROM operator_intent WHERE id=1').fetchone()
        return bool(row and row[0]==0 and row[1]==1)
    def mark_disarm_released(self):
        if self.arm_deny_path is not None:
            directory=os.path.dirname(os.path.abspath(self.arm_deny_path))
            fd,tmp=tempfile.mkstemp(prefix='.operator-disarmed-',dir=directory)
            try:
                with os.fdopen(fd,'w',encoding='ascii') as f:
                    f.write('operator disarm released\n');f.flush();os.fsync(f.fileno())
                os.replace(tmp,self.arm_deny_path)
                dfd=os.open(directory,os.O_RDONLY)
                try:os.fsync(dfd)
                finally:os.close(dfd)
            finally:
                try:os.unlink(tmp)
                except FileNotFoundError:pass
        with self.db:
            self.db.execute('UPDATE operator_intent SET arm_requested=0,release_verified=1 WHERE id=1')
            self.db.execute("UPDATE state SET dirty=0,phase='operator disarm released' WHERE id=1")
    def set_arm_requested(self,value):
        if type(value) is not bool:raise TypeError('operator intent')
        if value:
            # Store the positive preference before removing a fail-closed
            # disarm marker. If either step fails, startup remains disarmed.
            with self.db:
                self.db.execute('UPDATE operator_intent SET arm_requested=1,release_verified=0 WHERE id=1')
            if self.arm_deny_path is not None:
                try:
                    os.unlink(self.arm_deny_path)
                    dfd=os.open(os.path.dirname(os.path.abspath(self.arm_deny_path)),os.O_RDONLY)
                    try:os.fsync(dfd)
                    finally:os.close(dfd)
                except FileNotFoundError:pass
            return
        # A separate durable marker means an explicit DISARM still wins after
        # a SQLite write failure, provided the app data directory is writable.
        # If both stores fail, Runtime reports persistence_fault and remains
        # disarmed in memory; no software can persist through total storage loss.
        marker_written=False;marker_error=None
        if self.arm_deny_path is not None:
            try:
                directory=os.path.dirname(os.path.abspath(self.arm_deny_path))
                fd,tmp=tempfile.mkstemp(prefix='.operator-disarmed-',dir=directory)
                try:
                    with os.fdopen(fd,'w',encoding='ascii') as f:
                        f.write('operator disarm requested\n');f.flush();os.fsync(f.fileno())
                    os.replace(tmp,self.arm_deny_path)
                    dfd=os.open(directory,os.O_RDONLY)
                    try:os.fsync(dfd)
                    finally:os.close(dfd)
                    marker_written=True
                finally:
                    try:os.unlink(tmp)
                    except FileNotFoundError:pass
            except OSError as exc:marker_error=exc
        with self.db:
            try:self.db.execute('UPDATE operator_intent SET arm_requested=0,release_verified=0 WHERE id=1')
            except sqlite3.Error:
                if marker_written:raise
                if marker_error is not None:raise
                raise

def instant(t): return datetime.fromisoformat(t).timestamp()

def sale_allowed(grid_kw,continuing):
    return grid_kw<=-.25 or (continuing and grid_kw<-.1)
