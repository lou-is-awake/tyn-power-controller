"""Native executor mechanics retained from the prior app, with clean Vo/Va resolve."""
from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_DOWN
from math import isfinite
import threading
import time

from engine import Plant as EnginePlant, Slot, Decision, Intent, vo, va, decide
from native_bridge import to_native_intent, normalize_total_load_kw, require_net_plant_pv_kw
from runtime_types import SAFE, RELEASE, Target, validate, LIMIT, HA, instant, sale_allowed

_USE_LAST_BACKUP = object()


def _canonical_target(target, hard_limits=None):
    """Quantize targets without rounding past the physical/configured cap."""
    # SAFE is a fixed verified physical profile, independent of economic
    # dispatch settings. It is also the DISARM destination.
    if target==SAFE:return SAFE
    limits=LIMIT if hard_limits is None else hard_limits
    result={}
    for key in ('export','pcs','charge','discharge'):
        raw=Decimal(str(getattr(target,key)))
        cap=min(Decimal(str(LIMIT[key])),Decimal(str(limits.get(key,LIMIT[key]))))
        value=Decimal(str(round(float(raw),2)))
        if value>cap:
            value=(cap*100).to_integral_value(rounding=ROUND_DOWN)/100
        if raw>0 and value<=0:
            raise ValueError('positive '+key+' target is below actuator command resolution')
        result[key]=float(value)
    return replace(target,**result)


def _matches_numeric_command(actual, target):
    """Require exact zero; allow positive readbacks within inclusive 0.01."""
    actual, target = float(actual), float(target)
    if target == 0.0:
        return actual == 0.0
    return abs(Decimal(str(actual)) - Decimal(str(target))) <= Decimal('0.01')


def _q1_obligations(plan):
    """JSON-safe, time-phased Q1 demand increments from the Vo cumulative curve."""
    previous = 0.0
    result = []
    for due_at, cumulative in getattr(plan.q1_firm_need, 'cumulative_kwh', ()):
        current = max(0.0, float(cumulative))
        increment = max(0.0, current - previous)
        previous = current
        if increment > 1e-9:
            result.append({"due_at": due_at.isoformat(),
                           "incremental_kwh": increment,
                           "cumulative_kwh": current})
    return result


@dataclass(frozen=True)
class DispatchSettings:
    capacity_kwh: float
    charge_kw: float
    discharge_kw: float
    pcs_kw: float
    site_import_kw: float
    export_kw: float
    eta_charge: float
    eta_grid_charge: float
    eta_discharge: float
    auxiliary_load_w: float
    curtailment_threshold_aud_kwh: float
    stored_sale_floor_c_kwh: float = 5.0
    wear_c_kwh: float = 0.0

    def __post_init__(self):
        vals=(self.capacity_kwh,self.charge_kw,self.discharge_kw,self.pcs_kw,
              self.site_import_kw,self.export_kw,self.eta_charge,self.eta_grid_charge,
              self.eta_discharge,self.auxiliary_load_w,self.curtailment_threshold_aud_kwh,
              self.stored_sale_floor_c_kwh,self.wear_c_kwh)
        if any(not isinstance(x,(int,float)) or isinstance(x,bool) or not isfinite(float(x)) for x in vals):
            raise ValueError('dispatch settings must be finite')
        if self.capacity_kwh<=0 or min(self.charge_kw,self.discharge_kw,self.pcs_kw,
            self.site_import_kw,self.export_kw,self.auxiliary_load_w,self.curtailment_threshold_aud_kwh,self.wear_c_kwh)<0:
            raise ValueError('dispatch settings out of range')
        if self.export_kw>10 or self.pcs_kw>12 or self.site_import_kw>12:
            raise ValueError('dispatch limit exceeds verified contract cap')
        if not 0<self.eta_charge<=1 or not 0<self.eta_grid_charge<=1 or not 0<self.eta_discharge<=1:
            raise ValueError('efficiency')


@dataclass(frozen=True)
class AuthorizationRecord:
    generation:int
    command_id:int
    target:Target
    price_slot:int
    price_interval_end:float
    price_issued:float
    price_import_aud_kwh:float
    price_export_aud_kwh:float
    role_freshness_deadlines:tuple
    manual_expiry:float
    protective_floor:float
    reserve_cutoff:float
    curtailment_threshold_aud_kwh:float
    created_monotonic:float
    expires_monotonic:float
    transition_deadline_monotonic:float
    # `expires_monotonic` is the immutable market/manual authority cap.
    # SOC qualification is a separate renewable lease owned by the telemetry
    # source.  Keeping the two clocks separate prevents unchanged SOC plus
    # fresh same-plant battery-power evidence from ending an otherwise valid
    # command every 120 seconds.
    soc_lease_deadline_monotonic:float


class Controller:
    def __init__(self,device,journal,clock,observe,forecast,dispatch=None):
        self.dispatch=dispatch
        self.dev,self.j,self.clock,self.observe,self.forecast=device,journal,clock,observe,forecast
        self.lock=threading.Lock()
        # The only lock that protects the actual command channel. Planning and
        # recorder work never hold this lock; SAFE has priority over new writes.
        self.writer_lock=threading.RLock()
        self.writer_owned=True
        self.released=False
        self.release_pending=False
        self.manual_authority=None
        self.safety_pending=bool(journal.dirty())
        self.safety_latched=bool(journal.dirty())
        self.last_intended_target=None
        self.last_intended_backup=None
        self.last_signal_fingerprint=None
        self.last_guard_fingerprint=None
        self.intent_deadline_mono=0.0
        self.intent_hard_deadline_mono=0.0
        self.intent_soc_lease_deadline_mono=0.0
        self.generation=0
        self.command_id=0
        self.authorization=None
        self.transition_active=False
        self.transition_deadline_mono=0.0
        self.confirmed_signal_at=None
        self.dispatch_started_mono=None
        self.first_command_mono=None
        self.readback_verified_mono=None
        self.last_runtime_progress_mono=time.monotonic()
        self.safety_attempts=0
        self.safety_verified_at=None
        self.armed=False
        self.sale_slot=None
        self.cache=None
        self.last_decision_record=None
        self.preview_decision_record=None
        self.precomputed_vo=None
        self.timing={}
        self._readback_values={}
        self._readback_at=None
        self._journal_pending=None
        self.reason='recovery required' if journal.dirty() else 'disarmed'
        self.last_safety_cause=None
        self.last_dispatch_error=None
        # Only a verified market-rollover SAFE that explicitly retained an
        # already armed authority may supersede a planner without revoking it.
        self.preserved_market_generation=None
    def _read(self,key):
        """Read once for the executor and cache that same observed value for UI."""
        value=self.dev.read(key)
        self._readback_values[key]=value
        self._readback_at=self.clock()
        return value
    def _canonical_target(self,target,hard_limits=None):
        limits={}
        if self.dispatch is not None:
            limits.update({'export':self.dispatch.export_kw,'pcs':self.dispatch.pcs_kw,
                           'charge':self.dispatch.charge_kw,'discharge':self.dispatch.discharge_kw})
            if target.mode=='buy':
                limits['pcs']=min(limits['pcs'],self.dispatch.site_import_kw)
                limits['charge']=min(limits['charge'],self.dispatch.site_import_kw)
        if hard_limits:
            for key,value in hard_limits.items():
                limits[key]=min(float(value),float(limits.get(key,LIMIT[key])))
        return _canonical_target(target,limits or None)
    def readback_snapshot(self):
        """Return only values already observed by executor reads; never touches device."""
        with self.lock:
            return {"observed_at":self._readback_at,"fields":deepcopy(self._readback_values),
                "armed":self.armed,"dirty":self.j.dirty()}
    def last_decision_snapshot(self):
        """Copy the exact last decide() result captured by resolve()."""
        with self.lock:return deepcopy(self.last_decision_record)
    def arm(self):
        with self.lock:
            if self.j.dirty() or self.safety_pending or not self.writer_owned:
                raise RuntimeError('verified SAFE and persistence required')
            self.safety_latched=False
            self.generation+=1
            self.armed=True
    def release(self):
        return self.safe_now('explicit release',release_after_verified=True)
    def _set(self,k,v,valid):
        if k in ('export','pcs','charge','discharge','backup'):
            v=round(float(v),2)
        validate(k,v)
        def matches():
            x=self._read(k)
            validate(k,x)
            if k=='mode':return x==v
            return _matches_numeric_command(x,v)
        for _ in range(3):
            if matches(): return
            if not valid(): raise RuntimeError('authority changed')
            if self.first_command_mono is None:self.first_command_mono=time.monotonic()
            self.dev.write(k,v)
            if isinstance(self.dev,HA):
                for _ in range(5):
                    if not valid(): raise RuntimeError('authority changed')
                    if matches(): return
                    time.sleep(.1)
        if not matches(): raise RuntimeError('readback '+k)
    def _apply_unlocked(self,target,valid,*,mode_first=False,backup=None,offgrid=False):
        target=self._canonical_target(target)
        desired=asdict(target)
        if offgrid: desired.pop('export')
        for k,v in desired.items(): validate(k,v)
        if mode_first:
            order=['mode','charge','discharge','pcs'] if offgrid else ['mode','pcs','charge','discharge','export']
        else:
            tighten=[k for k in LIMIT if self._read(k)>desired[k]]
            order=tighten+['mode']+[k for k in LIMIT if k not in tighten]
        if backup is not None:
            desired['backup']=backup
            order.append('backup')
        for k in order: self._set(k,desired[k],valid)
        for k,v in desired.items():
            x=self._read(k)
            validate(k,x)
            if (x!=v if k=='mode' else not _matches_numeric_command(x,v)):
                raise RuntimeError('final readback '+k)
            if target!=SAFE and k in LIMIT and not self._readback_within_hard_cap(k,x,desired['mode']):
                raise RuntimeError('final readback exceeds hard cap '+k)
        if not valid(): raise RuntimeError('final authority')
    def _apply(self,target,valid,*,mode_first=False,backup=None,offgrid=False):
        # Every device write is serialized here. The heartbeat can set the
        # safety latch without taking planner/runtime/recorder locks.
        if not self.writer_lock.acquire(timeout=2.0):
            raise TimeoutError('device writer busy')
        try:
            return self._apply_unlocked(target,valid,mode_first=mode_first,
                                        backup=backup,offgrid=offgrid)
        finally:self.writer_lock.release()

    def _best_effort_journal(self,dirty,phase):
        # Safety only records an in-memory persistence intent. Runtime flushes it
        # after its next successful recorder transaction; SQLite never gates SAFE.
        self._journal_pending=(bool(dirty),str(phase))

    def flush_journal(self):
        """Best-effort persistence outside SAFE; caller must already own its DB transaction."""
        item=self._journal_pending
        if item is None:return True
        dirty,phase=item
        try:
            self.j.mark(dirty,phase)
            self._journal_pending=None
            cb=getattr(self,'on_journal',None)
            if cb:cb(True,dirty,phase)
            return True
        except Exception:
            cb=getattr(self,'on_journal',None)
            if cb:cb(False,dirty,phase)
            return False

    def safe_now(self,reason='safety request',*,keep_armed_after_verified=False,release_after_verified=False):
        """Unconditional SAFE operation. No telemetry, market, DB or health gate."""
        owner=getattr(self,'owner',None)
        # A verified operator DISARM relinquishes this process's command
        # authority. Repeated/stale SAFE requests are idempotent until the
        # owner explicitly persists ARM again; a pending release still retries.
        if (self.released and owner is not None and not owner.arm_requested and
                not self.release_pending):
            return True
        was_armed=self.armed
        if release_after_verified:
            self.release_pending=True
            self.released=False
        self.manual_authority=None
        self.preserved_market_generation=None
        self.safety_pending=True
        self.last_safety_cause=str(reason)
        self.safety_latched=True
        self.generation+=1
        self.authorization=None
        self.armed=False
        self.cache=None
        self.sale_slot=None
        self.last_intended_target=None
        self.last_signal_fingerprint=None
        self.last_guard_fingerprint=None
        self.intent_deadline_mono=0.0
        self.intent_hard_deadline_mono=0.0
        self.intent_soc_lease_deadline_mono=0.0
        self.transition_active=False
        self.transition_deadline_mono=0.0
        self.reason='SAFE_PENDING: '+str(reason)
        self.safety_attempts+=1
        if not self.writer_owned:
            self.reason='SAFE_PENDING: writer ownership unavailable'
            cb=getattr(self,'on_safe',None)
            if cb:cb(False,self.reason)
            return False
        if not self.writer_lock.acquire(timeout=2.0):
            self.reason='SAFE_PENDING: device writer timeout'
            cb=getattr(self,'on_safe',None)
            if cb:cb(False,self.reason)
            return False
        try:
            # Read through the configured gateway before deciding whether writes are needed.
            try:
                matched=(self._read('mode')=='self' and self._read('export')==0.0 and
                    _matches_numeric_command(self._read('pcs'),SAFE.pcs) and
                    _matches_numeric_command(self._read('charge'),SAFE.charge) and
                    _matches_numeric_command(self._read('discharge'),SAFE.discharge))
            except Exception:matched=False
            if not matched:
                self._apply_unlocked(SAFE,lambda:self.writer_owned)
            # _apply performs fresh readback for every field, including strict zero export.
            self._read('mode');self._read('export');self._read('pcs');self._read('charge');self._read('discharge')
            safe_backup=self._read('backup')
            validate('backup',safe_backup)
            if not (self._readback_values['mode']=='self' and self._readback_values['export']==0.0 and
                    _matches_numeric_command(self._readback_values['pcs'],SAFE.pcs) and
                    _matches_numeric_command(self._readback_values['charge'],SAFE.charge) and
                    _matches_numeric_command(self._readback_values['discharge'],SAFE.discharge)):
                raise RuntimeError('SAFE readback mismatch')
            self.safety_pending=False
            self.armed=bool(keep_armed_after_verified and was_armed)
            if self.release_pending:
                self.release_pending=False
                self.released=True
                self.armed=False
            if self.armed and str(reason) in (
                'fresh market authority requires SAFE re-evaluation',
                'confirmed price interval changed','market authority changed',
                'market authority awaiting confirmed paired price'):
                self.preserved_market_generation=self.generation
            self.last_intended_target=SAFE
            self.last_intended_backup=safe_backup
            self.safety_verified_at=time.monotonic()
            self.readback_verified_mono=self.safety_verified_at
            self.reason='SAFE_VERIFIED'
            self._best_effort_journal(False,'safe verified')
            cb=getattr(self,'on_safe',None)
            if cb:cb(True,reason)
            return True
        except Exception as exc:
            self.reason='SAFE_PENDING: '+type(exc).__name__
            self.safety_pending=True
            self._best_effort_journal(True,'safe pending')
            cb=getattr(self,'on_safe',None)
            if cb:cb(False,self.reason)
            return False
        finally:self.writer_lock.release()

    def _manual_guard_reason(self,mode):
        owner=getattr(self,'owner',None)
        if owner is None or not owner.online:return 'Manual dispatch blocked: runtime is offline.'
        if not owner.arm_requested:return 'Manual dispatch blocked: operator ARM is not active.'
        if not self.writer_owned:return 'Manual dispatch blocked: executor writer ownership is unavailable.'
        if owner.persistence_fault:return 'Manual dispatch blocked: persistence reconciliation is pending.'
        if self.safety_pending:return 'Manual dispatch blocked: SAFE readback is pending.'
        try:status=owner.source.telemetry_status()
        except Exception:return 'Manual dispatch blocked: physical authority readback is unavailable.'
        checks=(('remote','on','remote authority is off or unavailable'),
                ('grid','On Grid','grid is off or unavailable'),
                ('running','Normal','equipment is not running normally'),
                ('alarms','No Alarm','equipment alarm is active or unavailable'))
        for role,expected,why in checks:
            if (status.get(role) or {}).get('value')!=expected:
                return 'Manual dispatch blocked: '+why+'.'
        if mode=='export_pv':
            try:p=owner.source.observe()
            except Exception:p=None
            if p is None or not p.ready or not p.soc_fresh(self.clock()):
                return 'Manual export blocked: fresh valid SOC is required for reserve protection.'
            if p.soc<=max(p.floor,p.cutoff):
                return 'Manual export blocked: SOC is at or below the protected reserve boundary.'
            try:
                if self.j.latch():return 'Manual export blocked: reserve recovery is still latched.'
            except Exception:return 'Manual export blocked: reserve state is unavailable.'
        return None

    def manual_select(self,mode,until=0.0):
        """Apply one explicit operator profile without economic/forecast authority.

        Physical authority is rechecked before and throughout the serialized
        transition. The profile is published only after its full readback.
        """
        if mode not in ('self','standby','charge_pv','export_pv'):
            raise ValueError('manual profile')
        owner=getattr(self,'owner',None)
        if owner is None:raise RuntimeError('Manual dispatch blocked: runtime owner is unavailable.')
        if not owner.arm_requested:
            raise RuntimeError('Manual dispatch blocked: operator ARM is not active.')
        with self.lock:
            if self.released or self.release_pending:
                raise RuntimeError('Manual dispatch blocked: DISARM release is complete or pending.')
            reason=self._manual_guard_reason(mode)
            if reason:
                self.safe_now('manual physical authority blocked',keep_armed_after_verified=True)
                raise RuntimeError(reason)
            d=self.dispatch
            if d is None:raise RuntimeError('Manual dispatch blocked: configured controller limits are unavailable.')
            export=min(10.0,float(d.export_kw))
            if mode=='self':target=self._canonical_target(Target('self',export,float(d.pcs_kw),float(d.charge_kw),float(d.discharge_kw)))
            elif mode=='standby':target=self._canonical_target(Target('standby',0.0,float(d.pcs_kw),float(d.charge_kw),float(d.discharge_kw)))
            elif mode=='charge_pv':
                pcs=min(float(d.pcs_kw),float(d.site_import_kw))
                target=self._canonical_target(Target('buy',0.0,pcs,min(float(d.charge_kw),float(d.site_import_kw)),0.0))
            else:target=self._canonical_target(Target('sell',export,float(d.pcs_kw),float(d.charge_kw),float(d.discharge_kw)))
            self.armed=True
            if not self.safe_now('manual profile transition preflight',keep_armed_after_verified=True):
                raise RuntimeError('Manual dispatch blocked: SAFE readback is pending.')
            self.armed=True
            reason=self._manual_guard_reason(mode)
            if reason:
                self.safe_now('manual physical authority lost',keep_armed_after_verified=True)
                raise RuntimeError(reason)
            if not self.writer_lock.acquire(timeout=2.0):
                self.safe_now('manual writer unavailable',keep_armed_after_verified=True)
                raise RuntimeError('Manual dispatch blocked: serialized device writer is unavailable.')
            generation=self.generation+1
            self.generation=generation
            self.first_command_mono=None
            try:
                def valid():return (self.generation==generation and self.armed and
                    not self.safety_pending and self.writer_owned and
                    self._manual_guard_reason(mode) is None)
                self._apply_unlocked(target,valid,mode_first=True)
                if not valid() or not self._actual_matches_target(target):
                    raise RuntimeError('manual final readback')
                self.last_intended_target=target
                self.last_intended_backup=self._read('backup')
                self.authorization=None
                self.cache=None
                self.sale_slot=None
                self.reason={'self':'manual self-consume','standby':'manual standby',
                    'charge_pv':'manual charge','export_pv':'manual export'}[mode]
                self.manual_authority={'mode':mode,'until':float(until),'target':target,
                    'generation':generation}
                self.last_dispatch_error=None
                self.intent_deadline_mono=0.0
                self.intent_hard_deadline_mono=0.0
                self.intent_soc_lease_deadline_mono=0.0
                self.readback_verified_mono=time.monotonic()
            except Exception as exc:
                self.last_dispatch_error=f'{type(exc).__name__}: {exc}'
                self.safe_now('manual transition verification failed',keep_armed_after_verified=True)
                raise RuntimeError('Manual dispatch failed verification; SAFE requested.') from exc
            finally:self.writer_lock.release()

    def mark_runtime_progress(self):
        self.last_runtime_progress_mono=time.monotonic()

    def _verified_preserved_market_safe(self,prior_generation):
        """A newer market generation may safely replace a stale plan only if
        SAFE completed, the prior arm was deliberately retained, and readback
        still matches. A fault, revoke, pending SAFE or failed readback returns
        false without changing the newer generation.
        """
        if (self.generation==prior_generation or self.preserved_market_generation!=self.generation or
            not self.armed or self.safety_pending or not self.writer_owned or
            self.reason!='SAFE_VERIFIED' or self.last_intended_target!=SAFE):
            return False
        # A normal dispatch marks the journal dirty before planning; SAFE queues
        # its verified clean state without waiting on SQLite. Before replanning,
        # flush that queued state best-effort so a real persistence failure
        # inhibits economics without undoing verified SAFE.
        if self._journal_pending is not None and not self.flush_journal():return False
        if self.j.dirty():return False
        if not self.writer_lock.acquire(timeout=2.0):return False
        try:return self._actual_matches_target(SAFE)
        except Exception:return False
        finally:self.writer_lock.release()

    @staticmethod
    def _normal_price_wait(p,t,slot):
        """Fresh, structurally valid current-slot estimates only: no prices authorized."""
        s=p.signal
        return bool(p.ready and p.remote and p.grid=='on' and p.healthy and not p.locked and
            p.schedule_valid and not p.release_requested and .02<=p.floor<=.40 and
            s.slot==slot and s.confirmed is False and not s.fault and s.polling and
            s.issued is not None and 0<=t-s.issued<420)

    def heartbeat_check(self,now_mono=None):
        """Independent read-only MATCH check; failure invokes SAFE only."""
        now_mono=time.monotonic() if now_mono is None else float(now_mono)
        if self.released:return True
        owner=getattr(self,'owner',None)
        if owner is not None and not owner.arm_requested:
            # Only a pending operator SAFE release may cause an unarmed
            # heartbeat to write. A stale target/ownership bit is not authority.
            if self.release_pending:return self.safe_now('retry pending operator SAFE release')
            return True
        # Resolve manual and automatic state only while holding the physical
        # writer lock. A heartbeat can otherwise snapshot manual=None during
        # manual_select's SAFE preflight, queue behind its writes, then assess
        # the newly written manual profile as an automatic command with no
        # AuthorizationRecord and incorrectly force SAFE.
        if not self.writer_lock.acquire(timeout=2.0):
            return self.safe_now('heartbeat readback writer timeout')
        try:
            # DISARM may have completed while this check waited for the writer.
            if self.released:return True
            if owner is not None and not owner.arm_requested:
                if self.release_pending:return self.safe_now('retry pending operator SAFE release')
                return True
            if self.safety_pending:return self.safe_now('retry pending SAFE')
            observed_generation=self.generation
            manual=self.manual_authority
            if manual is not None:
                if manual['until']>0 and self.clock()>=manual['until']:
                    return self.safe_now('manual profile expired',keep_armed_after_verified=True)
                reason=self._manual_guard_reason(manual['mode'])
                if self.generation!=observed_generation:return True
                if reason:
                    return self.safe_now('manual physical authority invalid',keep_armed_after_verified=True)
                if not self.writer_owned:return False
                try:matches=self._actual_matches_target(manual['target'])
                except Exception:matches=False
                if self.generation!=observed_generation:return True
                if not matches:
                    return self.safe_now('manual profile mismatch',keep_armed_after_verified=True)
                return True

            expected=self.last_intended_target
            expected_backup=self.last_intended_backup
            if expected is None:
                if self.armed:return self.safe_now('armed without verified intent')
                return True
            if not self.writer_owned:return False
            intermediate=False
            # Read device state using the target and generation published under
            # this same lock; no transition can publish a different mode.
            values={k:self._read(k) for k in ('mode','export','pcs','charge','discharge')}
            actual_safe=self._target_matches_values(values,SAFE)
            actual_backup=self._read('backup')
            backup_matches=(expected_backup is None or
                _matches_numeric_command(actual_backup,round(float(expected_backup),2)))
            if actual_safe and expected==SAFE and backup_matches:return True
            same=self._target_matches_values(values,expected)
            same=same and backup_matches
            if not same and self.transition_active and now_mono<self.transition_deadline_mono:
                intermediate=True
            # safe_now may request a generation while queued on writer_lock.
            # Do not validate an observation from the prior generation.
            if self.generation!=observed_generation:return True
        except Exception:
            return self.safe_now('heartbeat observation failed')
        finally:self.writer_lock.release()
        try:
            # A newer safety/dispatch generation may have completed while the
            # independent heartbeat was inspecting telemetry. Its observation
            # is obsolete; do not let it revoke the newer authority.
            if self.generation!=observed_generation:return True
            t=self.clock();p=self.observe();slot=int(t//300)*300
            if self._normal_price_wait(p,t,slot):
                # An ordinary interval boundary is not an operator disarm.
                # Keep only the existing arm request after verified SAFE; an
                # unexpected device mismatch remains a revoking safety fault.
                if self.armed and same:
                    if (expected==SAFE and self.preserved_market_generation==self.generation and
                        self.reason=='SAFE_VERIFIED'):
                        return True
                    return self.safe_now('market authority awaiting confirmed paired price',
                                         keep_armed_after_verified=True)
                if not self.armed and actual_safe:return True
                return self.safe_now('market authority invalid')
            valid=(p.ready and p.remote and p.grid=='on' and p.healthy and not p.locked and
                p.schedule_valid and p.signal.confirmed is True and not p.signal.fault and
                p.signal.slot==slot and p.signal.issued is not None and
                0<=t-p.signal.issued<420 and
                (p.manual in ('auto','self') or t<p.manual_until))
            if not same and not intermediate:
                auth=self.authorization
                refreshed=(expected!=SAFE and self.armed and valid and auth is not None and
                    auth.generation==self.generation and auth.target==expected and
                    (auth.price_slot!=p.signal.slot or auth.price_import_aud_kwh!=p.signal.buy or
                     auth.price_export_aud_kwh!=p.signal.fit or
                     auth.curtailment_threshold_aud_kwh!=self.dispatch.curtailment_threshold_aud_kwh or
                     t>=auth.price_interval_end))
                if refreshed:return self.safe_now('fresh market authority requires SAFE re-evaluation',keep_armed_after_verified=True)
                return self.safe_now('native profile mismatch')
            if not self.armed:return self.safe_now('disarmed with non-SAFE device state')
            if expected!=SAFE:
                auth=self.authorization
                if auth is None or auth.generation!=self.generation or auth.target!=expected:
                    return self.safe_now('authorization record invalid')
                if (auth.price_slot!=p.signal.slot or auth.price_import_aud_kwh!=p.signal.buy or
                    auth.price_export_aud_kwh!=p.signal.fit or
                    auth.curtailment_threshold_aud_kwh!=self.dispatch.curtailment_threshold_aud_kwh or
                    t>=auth.price_interval_end):
                    if valid:return self.safe_now('market authority changed',keep_armed_after_verified=True)
                    return self.safe_now('market authority invalid')
                current_deadlines=(self.forecast.role_freshness_deadlines()
                    if hasattr(self.forecast,'role_freshness_deadlines') else auth.role_freshness_deadlines)
                if any(deadline is None or t>=deadline for _,deadline in current_deadlines):
                    return self.safe_now('role freshness deadline expired')
                # Refresh source-owned qualification before acting on the
                # previous cached expiry.  The role lease can move forward
                # only when the provider independently reports a fresh,
                # valid same-plant source.  Market and manual authority remain
                # fixed at the deadlines captured with this command.
                hard_deadline=min(float(auth.expires_monotonic),
                    float(self.intent_hard_deadline_mono or auth.expires_monotonic))
                soc_lease_until=float(p.soc_valid_until())
                if (not isfinite(soc_lease_until) or not p.soc_fresh(t) or
                        soc_lease_until<=t or now_mono>=hard_deadline):
                    if (valid and self.authorization is not None and
                            self.authorization.price_slot!=p.signal.slot):
                        return self.safe_now('confirmed price interval changed',keep_armed_after_verified=True)
                    return self.safe_now('intent or runtime heartbeat expired')
                if expected.mode=='sell':
                    protected=max(p.floor,p.cutoff,p.spike_floor if p.signal.fit>=p.spike else 0.0)
                    if p.soc<=protected:return self.safe_now('protective SOC boundary reached')
                soc_lease_deadline=now_mono+max(0.0,soc_lease_until-t)
                # `expires_monotonic` is the hard market/manual cap.  The
                # effective heartbeat wake is the earlier of that cap and the
                # latest source-owned SOC lease.  This never changes a command,
                # generation, price pair, or action target.
                self.intent_hard_deadline_mono=hard_deadline
                self.intent_soc_lease_deadline_mono=soc_lease_deadline
                self.intent_deadline_mono=min(hard_deadline,soc_lease_deadline)
                self.authorization=replace(auth,
                    role_freshness_deadlines=tuple(current_deadlines),
                    soc_lease_deadline_monotonic=soc_lease_deadline)
                if (now_mono>=self.intent_deadline_mono or
                        now_mono-self.last_runtime_progress_mono>=30.0):
                    return self.safe_now('intent or runtime heartbeat expired')
                signal_fingerprint=(p.signal.slot,p.signal.buy,p.signal.fit)
                guard_fingerprint=(p.remote,p.grid,p.healthy,p.locked,p.floor,p.cutoff,
                    p.glide_enabled,p.schedule_valid,p.manual,p.manual_until,
                    p.negative,p.spike,p.spike_floor,p.spike_authorised)
                valid=valid and signal_fingerprint==self.last_signal_fingerprint and guard_fingerprint==self.last_guard_fingerprint
            if not valid:return self.safe_now('heartbeat input or authority invalid')
            if intermediate:return True
            return True
        except Exception:
            return self.safe_now('heartbeat observation failed')
    def _release(self):
        return self.safe_now('release')

    def _actual_matches_target(self,target,*,backup=_USE_LAST_BACKUP):
        """Freshly compare gateway state with one verified profile.

        This check deliberately runs at every ordinary executor entry, before
        observing prices or asking Vo/Va for another action.  A previously
        healthy controller flag cannot stand in for actual device MATCH.
        """
        values={k:self._read(k) for k in ('mode','export','pcs','charge','discharge')}
        if not self._target_matches_values(values,target):return False
        expected_backup=self.last_intended_backup if backup is _USE_LAST_BACKUP else backup
        if expected_backup is not None:
            return _matches_numeric_command(self._read('backup'),round(float(expected_backup),2))
        return True

    def _target_matches_values(self,values,target):
        target=self._canonical_target(target)
        if values['mode']!=target.mode:return False
        if not all(_matches_numeric_command(values[key],getattr(target,key))
                   for key in ('export','pcs','charge','discharge')):
            return False
        if target==SAFE:return True
        return all(self._readback_within_hard_cap(key,values[key],target.mode)
                   for key in ('export','pcs','charge','discharge'))

    def _readback_within_hard_cap(self,key,value,mode):
        hard=LIMIT[key]
        if self.dispatch is not None:
            hard=min(hard,float(getattr(self.dispatch,{
                'export':'export_kw','pcs':'pcs_kw','charge':'charge_kw',
                'discharge':'discharge_kw'}[key])))
            if mode=='buy' and key in ('pcs','charge'):
                hard=min(hard,float(self.dispatch.site_import_kw))
        return float(value)<=hard

    def tick(self):
        with self.lock:
            if self.released:return
            owner=getattr(self,'owner',None)
            if owner is not None and not owner.arm_requested:
                if self.release_pending:self.safe_now('retry pending operator SAFE release')
                return
            if self.safety_pending:
                self.safe_now('pending safety latch')
                return
            manual=self.manual_authority
            if manual is not None:
                if manual['until']>0 and self.clock()>=manual['until']:
                    self.safe_now('manual profile expired',keep_armed_after_verified=True)
                    return
                reason=self._manual_guard_reason(manual['mode'])
                if reason:
                    self.safe_now('manual physical authority invalid',keep_armed_after_verified=True)
                    return
                if not self._actual_matches_target(manual['target']):
                    self.safe_now('manual profile mismatch',keep_armed_after_verified=True)
                return
            # Each real dispatch pass starts by checking fresh physical
            # readback.  If an external mode/limit change raced ahead of the
            # periodic heartbeat, SAFE is the only permitted action this pass;
            # a later pass may assess fresh economics from verified SAFE.
            expected=self.last_intended_target
            if expected is None:
                self.safe_now('ordinary dispatch without verified profile')
                return
            mismatch=False
            if not self.writer_lock.acquire(timeout=2.0):
                self.safe_now('ordinary dispatch readback writer timeout')
                return
            try:
                mismatch=not self._actual_matches_target(expected)
            except Exception:
                mismatch=True
            finally:
                self.writer_lock.release()
            if mismatch:
                self.safe_now('ordinary dispatch actual profile mismatch')
                return
            # The current target matched fresh device readback. This is the
            # recovery evidence needed to clear a prior dispatch error.
            self.last_dispatch_error=None
            if not self.armed:
                if self.j.dirty():self.safe_now('dirty journal recovery')
                return
            # Planning may be delayed by forecast/optimization work. Bind its
            # result to the authority and actual profile that were verified
            # before planning began.
            planning_generation=self.generation
            starting_profile=expected
            planning_dispatch=self.dispatch
            active_generation=None
            self.expires=float('inf')
            try:
                p=self.observe()
                t=self.clock()
                slot=int(t//300)*300
                if p.release_requested:
                    # This is an explicit operator revoke, unlike a transient
                    # missing telemetry/communications condition.
                    owner=getattr(self,'owner',None)
                    if owner is not None:
                        owner.arm_requested=False
                        owner.arm_recovery_waiting=False
                        owner.arm_recovery_key=None
                    self.armed=False
                    self.cache=None
                    self._release()
                    return
                if not p.remote or p.grid not in ('on','off') or (p.grid=='on' and (not p.healthy or p.locked)):
                    self.safe_now('authority, grid or equipment health invalid')
                    return
                if p.grid=='off':
                    self.safe_now('off-grid')
                    return
                if not p.schedule_valid or not .02<=p.floor<=.40:
                    target,reason,until=SAFE,'invalid glide',slot+300
                    self.cache=None
                else:
                    # A fresh, structurally valid current-slot estimate is the
                    # ordinary Amber confirmation gap. End the prior market
                    # authority, verify SAFE, and retain only the already-live
                    # operator arm request. No estimate value is used below.
                    pending_pair=self._normal_price_wait(p,t,slot)
                    if pending_pair:
                        if (self.armed and self.last_intended_target==SAFE and
                            self.preserved_market_generation==self.generation and
                            not self.safety_pending and self.reason=='SAFE_VERIFIED'):
                            return
                        self.safe_now('market authority awaiting confirmed paired price',
                                      keep_armed_after_verified=True)
                        return
                    target,reason,until=self.resolve(p,t,slot)
                    target=self._canonical_target(target)
                if reason in ('safe','invalid glide'):
                    self.safe_now('invalid inputs or unsupported intent')
                    return
                self.j.mark(True,'applying')
                post_t=self.clock()
                post_p=self.observe()
                plan_invalid=(self.generation!=planning_generation or not self.armed or
                    self.safety_pending or not self.writer_owned or
                    self.last_intended_target!=starting_profile or
                    self.dispatch!=planning_dispatch or
                    not self._same_cycle_authority(p,post_p,target,slot,until,post_t) or
                    int(post_t//300)*300!=slot or not t<=post_t<until)
                if plan_invalid:
                    if self.generation!=planning_generation:
                        # A valid market rollover may have completed SAFE while
                        # this plan was running and explicitly retained the arm.
                        # Re-read current authority and compute a fresh plan;
                        # never let this obsolete result revoke the newer state.
                        if not self._verified_preserved_market_safe(planning_generation):return
                        p=self.observe();t=self.clock();slot=int(t//300)*300
                        if (not self.armed or self.safety_pending or not self.writer_owned or
                            not p.ready or not p.remote or p.grid!='on' or not p.healthy or p.locked):
                            self.safe_now('market rollover re-evaluation safety invalid')
                            return
                        if p.release_requested:
                            self.safe_now('market rollover re-evaluation revoked')
                            return
                        if not p.schedule_valid or not .02<=p.floor<=.40:
                            self.safe_now('market rollover re-evaluation glide invalid')
                            return
                        planning_generation=self.generation
                        starting_profile=SAFE
                        planning_dispatch=self.dispatch
                        target,reason,until=self.resolve(p,t,slot)
                        target=self._canonical_target(target)
                        if reason in ('safe','invalid glide'):
                            self.safe_now('market rollover re-evaluation has no valid intent')
                            return
                        post_t=self.clock();post_p=self.observe()
                        if (self.generation!=planning_generation or not self.armed or self.safety_pending or
                            not self.writer_owned or self.last_intended_target!=starting_profile or
                            self.dispatch!=planning_dispatch or
                            not self._same_cycle_authority(p,post_p,target,slot,until,post_t) or
                            int(post_t//300)*300!=slot or not t<=post_t<until):
                            if self.generation==planning_generation:
                                self.safe_now('replanned result invalidated before write')
                            return
                    else:
                        self.safe_now('planner result invalidated before write')
                        return

                # Keep the sole serial writer from final actual MATCH through
                # the transition. A safety request can still revoke the
                # generation; `valid` is checked immediately before each write.
                if not self.writer_lock.acquire(timeout=2.0):
                    self.safe_now('writer unavailable after planning')
                    return
                invalidated=False
                try:
                    if (self.generation!=planning_generation or not self.armed or
                        self.safety_pending or not self.writer_owned or
                        self.last_intended_target!=starting_profile or
                        self.dispatch!=planning_dispatch or
                        not self._same_cycle_authority(p,self.observe(),target,slot,until,self.clock()) or
                        self.clock()>=until or int(self.clock()//300)*300!=slot or
                        not self._actual_matches_target(starting_profile)):
                        invalidated=True
                    else:
                        self.dispatch_started_mono=time.monotonic()
                        self.generation+=1
                        active_generation=self.generation
                        self.first_command_mono=None
                        self.transition_active=True
                        self.transition_deadline_mono=self.dispatch_started_mono+10.0
                        def valid(): return (self.armed and not self.safety_pending and self.writer_owned and
                                             self.generation==active_generation and
                                             (self.first_command_mono is not None or
                                              self._actual_matches_target(starting_profile)) and
                                             self._same_cycle_authority(p,self.observe(),target,slot,until,self.clock()))
                        r=self._read('backup')
                        validate('backup',r)
                        transition_backup=r
                        in_spike=reason in ('spike','spike protected')
                        if in_spike and p.soc<=p.spike_floor: self.j.latch(True)
                        if p.glide_enabled and reason not in ('invalid glide','safe') and self.j.latch():
                            reenter=(p.soc>=round(p.spike_floor+.05,8) if in_spike else p.soc>round(p.floor+.05,8))
                            self._set('mode','self',valid)
                            if self._read('mode')!='self': raise RuntimeError('recovery mode')
                            if reenter:
                                self._set('backup',round(p.floor*100,2),valid)
                                transition_backup=round(p.floor*100,2)
                                self.j.latch(False)
                            elif not in_spike and p.floor>.055 and r>5.3:
                                self._set('backup',5.,valid)
                                transition_backup=5.
                            target,reason=Target(export=target.export),'reserve recovery'
                        elif in_spike and (r<4.7 or r<p.floor*100-.25):
                            target,reason=SAFE,'reserve blocked'
                        elif p.glide_enabled and not in_spike and reason not in ('invalid glide','safe') and abs(r-p.floor*100)>=.5:
                            self._set('mode','self',valid)
                            if self._read('mode')!='self': raise RuntimeError('glide mode')
                            self._set('backup',round(p.floor*100,2),valid)
                            transition_backup=round(p.floor*100,2)
                            target,reason=SAFE,'glide restored'
                        target=self._canonical_target(target)
                        self._apply_unlocked(target,valid)
                finally:
                    self.writer_lock.release()
                if invalidated:
                    if self.generation==planning_generation:
                        self.safe_now('planner result invalidated before write')
                    return
                if not self.writer_lock.acquire(timeout=2.0):
                    self.safe_now('writer unavailable after command')
                    return
                try:
                    if (self.generation!=active_generation or not self.armed or
                        self.safety_pending or not self.writer_owned or
                        not self._same_cycle_authority(p,self.observe(),target,slot,until,self.clock()) or
                        not self._actual_matches_target(target,backup=transition_backup)):
                        invalidated=True
                    else:
                        self.sale_slot=slot if reason=='VALUE_EXPORT' else None
                        self.reason=reason
                        self.expires=until
                        self.last_intended_target=target
                        self.confirmed_signal_at=p.signal.issued
                        # The intended reserve is part of this exact profile.
                        # Publish it only after the new value has independently
                        # passed readback above.
                        self.last_intended_backup=transition_backup
                        self.last_signal_fingerprint=(p.signal.slot,p.signal.buy,p.signal.fit)
                        self.last_guard_fingerprint=(p.remote,p.grid,p.healthy,p.locked,p.floor,p.cutoff,
                            p.glide_enabled,p.schedule_valid,p.manual,p.manual_until,
                            p.negative,p.spike,p.spike_floor,p.spike_authorised)
                        authorized_mono=time.monotonic()
                        # The selected command is bounded by the confirmed
                        # Amber interval, confirmation freshness, and (for a
                        # finite manual request) its operator expiry.  SOC is
                        # deliberately stored as a separate renewable source
                        # lease below.
                        hard_until=min(float(p.signal.slot+p.signal.duration),
                                       float(p.signal.issued)+420.0)
                        if p.manual in ('standby','charge_pv','export_pv') and t<p.manual_until:
                            hard_until=min(hard_until,float(p.manual_until))
                        hard_deadline=authorized_mono+max(0.0,hard_until-float(t))
                        soc_lease_deadline=authorized_mono+max(0.0,float(p.soc_valid_until())-float(t))
                        self.intent_hard_deadline_mono=hard_deadline
                        self.intent_soc_lease_deadline_mono=soc_lease_deadline
                        self.intent_deadline_mono=min(hard_deadline,soc_lease_deadline)
                        self.readback_verified_mono=time.monotonic()
                        self.transition_active=False
                        self.command_id+=1
                        self.preserved_market_generation=None
                        deadlines=self.forecast.role_freshness_deadlines() if hasattr(self.forecast,'role_freshness_deadlines') else ()
                        self.authorization=AuthorizationRecord(
                            self.generation,self.command_id,target,p.signal.slot,p.signal.slot+p.signal.duration,
                            float(p.signal.issued or t),float(p.signal.buy),float(p.signal.fit),tuple(deadlines),float(p.manual_until),float(p.floor),
                            float(p.cutoff),float(self.dispatch.curtailment_threshold_aud_kwh),
                            self.dispatch_started_mono,hard_deadline,self.transition_deadline_mono,
                            soc_lease_deadline)
                finally:
                    self.writer_lock.release()
                if invalidated:
                    if self.generation==active_generation:
                        self.safe_now('completed command invalidated before authorization')
                    return
                callback=getattr(self,'on_authorization',None)
                if callback:callback(self.authorization)
                # Persistence follows publication and never holds the device
                # writer while a journal/recorder can block.
                self.j.mark(True,'owned '+reason)
            except Exception as exc:
                self.transition_active=False
                self.last_dispatch_error=f'{type(exc).__name__}: {exc}'
                # An obsolete planner/transition must not mutate a generation
                # already established by an independent safety action.
                if self.generation==planning_generation or self.generation==active_generation:
                    self.safe_now('dispatch validation or transition failed')
    @staticmethod
    def _cycle(slots):
        """Return timestamped next-PV-start/end boundaries, never row ordinals.

        Persistence is ten elapsed minutes of contiguous forecast coverage.
        A coarse block is indivisible evidence: its boundary is reported at the
        block start and no within-block transition is fabricated.
        """
        pvs=[s.pv_kw for s in slots]; eps=.02; persistence=600.
        def run(start,pred):
            for i in range(max(0,start),len(slots)):
                elapsed=0.;j=i;expected=slots[i].start
                while j<len(slots) and pred(pvs[j]):
                    if slots[j].start!=expected:break
                    elapsed+=slots[j].minutes*60
                    expected=slots[j].start+timedelta(minutes=slots[j].minutes)
                    j+=1
                    if elapsed>=persistence:return i,slots[i].start
            return None
        if not pvs:return (None,None)
        if pvs[0]>eps:
            dusk=run(1,lambda x:x<=eps)
            if dusk is None:return (None,None)
            dawn=run(dusk[0]+1,lambda x:x>eps)
            if dawn is None:return (None,None)
            # Keep the established persistent darkness/dawn evidence, but let
            # Q4 use the covered next solar period without a near-dusk stage gate.
            next_dusk=run(dawn[0]+1,lambda x:x<=eps)
            return dawn[1],None if next_dusk is None else next_dusk[1]
        dawn=run(0,lambda x:x>eps)
        if dawn is None:return (None,None)
        dusk=run(dawn[0]+1,lambda x:x<=eps)
        return dawn[1],None if dusk is None else dusk[1]

    @staticmethod
    def _q2_cycle_complete(slots):
        """Retain the prior Q2/economic Stage-two gate independently of Q4."""
        if not slots:return False
        eps=.02;persistence=600.
        if slots[0].pv_kw<=eps:return True
        for i in range(1,len(slots)):
            if slots[i].pv_kw>eps:continue
            elapsed=0.;j=i;expected=slots[i].start
            while j<len(slots) and slots[j].pv_kw<=eps and slots[j].start==expected:
                elapsed+=slots[j].minutes*60
                expected=slots[j].start+timedelta(minutes=slots[j].minutes)
                j+=1
                if elapsed>=persistence:
                    return (slots[i].start-slots[0].start).total_seconds()<=persistence
            return False
        return False

    @staticmethod
    def _same_cycle_authority(before,after,target,slot,until,now):
        """Ignore ordinary fresh SOC movement while retaining all live gates."""
        if after is None or not after.soc_fresh(now):return False
        stable=(before.signal==after.signal and before.remote==after.remote and
            before.grid==after.grid and before.healthy==after.healthy and
            before.glide_enabled==after.glide_enabled and
            before.schedule_valid==after.schedule_valid and before.locked==after.locked and
            before.release_requested==after.release_requested and
            before.floor==after.floor and before.cutoff==after.cutoff and
            before.manual==after.manual and before.manual_until==after.manual_until and
            before.negative==after.negative and before.spike==after.spike and
            before.spike_floor==after.spike_floor and
            before.spike_authorised==after.spike_authorised and
            int(now//300)*300==slot and now<until)
        if not stable:return False
        if target.mode=='sell' and after.soc<=max(after.floor,after.cutoff):return False
        if (target.mode=='sell' and before.spike_authorised and
                after.spike_headroom_kwh is not None and after.spike_headroom_kwh<=.03):return False
        return True

    @staticmethod
    def _timing_iso(t):
        return datetime.fromtimestamp(float(t),timezone.utc).isoformat()

    def _planned_ev_window(self):
        inputs=getattr(self.forecast,'inputs',None)
        if inputs is None or not getattr(inputs,'ev_plan_committed',False):return None
        try:
            start=float(inputs.ev_plan_start);end=float(inputs.ev_plan_end)
            expiry=float(getattr(inputs,'ev_plan_expires_at',0.) or 0.)
            now=float(self.clock())
            if not (isfinite(start) and isfinite(end) and start<end and end>now and
                    (not expiry or expiry>now)):return None
            return (datetime.fromtimestamp(start,timezone.utc),
                    datetime.fromtimestamp(end,timezone.utc))
        except (AttributeError,TypeError,ValueError,OverflowError,OSError):return None

    def _planned_ev_windows(self):
        """Return effective forecast-only EV intervals and coverage status."""
        provider=self.forecast
        schedule=getattr(provider,'planned_ev_schedule',None)
        if not callable(schedule):
            oneoff=self._planned_ev_window()
            return (() if oneoff is None else (oneoff,)),True
        try:
            report=schedule()
            windows=tuple((datetime.fromtimestamp(float(a),timezone.utc),
                           datetime.fromtimestamp(float(b),timezone.utc))
                          for a,b in report.get('windows',()))
            return windows,bool(report.get('complete',True))
        except (AttributeError,TypeError,ValueError,OverflowError,OSError):
            # The engine must not qualify a sale if an enabled recurring EV
            # obligation could not be represented for the covered horizon.
            return (),False

    def precompute_vo(self,slot,*,dispatch_override=None):
        started=self.clock();mono=time.perf_counter_ns();result=None;status='error'
        try:
            result=self._precompute_vo_impl(slot,dispatch_override=dispatch_override)
            status='ready' if result else 'unavailable'
            return result
        finally:
            self.timing['vo_precompute']={'started_at':self._timing_iso(started),
                'completed_at':self._timing_iso(self.clock()),
                'duration_ms':round((time.perf_counter_ns()-mono)/1_000_000,3),
                'status':status,'slot_start':self._timing_iso(slot)}

    def _precompute_vo_impl(self,slot,*,dispatch_override=None):
        """Prepare the physical result for the next price interval without Amber authority."""
        d=self.dispatch if dispatch_override is None else dispatch_override
        if d is None:return False
        prior=self.precomputed_vo
        if (prior is not None and prior.get('slot')==slot and prior.get('dispatch')==d and
            0<=self.clock()-prior.get('at',0)<120):return not prior['plan'].issues
        p=self.observe()
        if not p.soc_fresh(self.clock()):return False
        snap=(self.forecast.physical_snapshot(slot) if hasattr(self.forecast,'physical_snapshot')
              else self.forecast.snapshot(slot))
        if not snap or instant(snap.get('as_of',''))!=slot:return False
        meta=snap.get('forecast_metadata',{})
        if meta.get('pv_boundary')!='NET_AC' or meta.get('pv_measurement_boundary')!='NET_AC':return False
        try:
            measurements=snap['measurements'];rows=snap['slots']
            if abs(float(measurements['soc'])-p.soc)>1e-7:return False
            prices=meta.get('amber_intervals',[]);engine_slots=[]
            for row in rows:
                st=instant(row['start']);imp=fit=None
                for price in prices:
                    a0=instant(price['start']);b0=instant(price['end'])
                    if a0<=st<b0:
                        imp=price.get('import_aud_kwh');fit=price.get('export_aud_kwh');break
                engine_slots.append(Slot(datetime.fromisoformat(row['start']),
                    max(1,int(round(float(row['duration_hours'])*60))),
                    require_net_plant_pv_kw(float(row['pv_dc_kw']),boundary='plant_net'),
                    normalize_total_load_kw(float(row['load_ac_kw']),auxiliary_w=d.auxiliary_load_w,
                        includes_auxiliary=False),None if imp is None else float(imp)*100,
                    None if fit is None else float(fit)*100,False,
                    price_fresh=imp is not None and fit is not None,telemetry_fresh=True,
                    reserve_kwh=float(row['reserve_soc'])*d.capacity_kwh,
                    current_interval=(len(engine_slots)==0)))
            next_start_at,next_end_at=self._cycle(engine_slots)
            if next_start_at is None:return False
            next_pv_start=next((i for i,row in enumerate(engine_slots) if row.start>=next_start_at),len(engine_slots))
            next_pv_end=(None if next_end_at is None else
                         next((i for i,row in enumerate(engine_slots) if row.start>=next_end_at),len(engine_slots)))
            plant=EnginePlant(d.capacity_kwh,p.soc*d.capacity_kwh,p.floor*d.capacity_kwh,
                d.charge_kw,d.discharge_kw,d.pcs_kw,d.site_import_kw,d.export_kw,
                d.eta_charge,d.eta_discharge,d.eta_grid_charge,1.0,d.wear_c_kwh,
                d.stored_sale_floor_c_kwh,d.curtailment_threshold_aud_kwh*100,p.cutoff*100)
            planned_evs,ev_schedule_complete=self._planned_ev_windows()
            plan=vo(plant,engine_slots,next_pv_start=next_pv_start,next_pv_end=next_pv_end,
                    planned_evs=planned_evs,ev_schedule_complete=ev_schedule_complete,
                    q2_cycle_complete=self._q2_cycle_complete(engine_slots))
            self.precomputed_vo={'slot':slot,'at':self.clock(),'soc':p.soc,'floor':p.floor,
                'dispatch':d,'snapshot':snap,'plan':plan}
            return not plan.issues
        except (KeyError,TypeError,ValueError,OverflowError,IndexError):
            self.precomputed_vo=None
            return False

    def resolve(self,p,t,slot,*,dispatch_override=None,record=True):
        started=self.clock();mono=time.perf_counter_ns()
        prior=self.last_decision_record if record else self.preview_decision_record
        result=None;status='error'
        try:
            result=self._resolve_impl(p,t,slot,dispatch_override=dispatch_override,record=record)
            details=self.last_decision_record if record else self.preview_decision_record
            if details is prior:
                status='blocked_before_vova'
            elif details.get('va',{}).get('status')=='unavailable':
                status='vo_complete_va_waiting'
            elif details.get('va',{}).get('status') in ('complete','ineligible'):
                status='vova_complete'
            else:
                status='exception_or_guard'
            if (record and status=='vova_complete' and details is not None and
                    details is not prior):
                details['slot_start']=self._timing_iso(slot)
                details['completed_at']=self._timing_iso(self.clock())
                details['read_only']=False
            return result
        finally:
            self.timing['va_resolve']={'started_at':self._timing_iso(started),
                'completed_at':self._timing_iso(self.clock()),
                'duration_ms':round((time.perf_counter_ns()-mono)/1_000_000,3),
                'status':status,'slot_start':self._timing_iso(slot),
                'read_only':not record}

    def _resolve_impl(self,p,t,slot,*,dispatch_override=None,record=True):
        end=slot+300
        safe=(SAFE,'safe',end)
        # Read-only previews use the same resolver and immutable settings, but
        # must not borrow or mutate the active executor's authorization cache.
        d=self.dispatch if dispatch_override is None else dispatch_override
        preview=not record
        if d is None or not p.soc_fresh(t) or not 0<=p.soc<=1:
            if not preview:self.cache=None
            return safe
        a=p.signal
        market_valid=not (a.fault or a.confirmed is not True or a.slot!=slot or not a.polling or
            a.duration!=300 or a.issued is None or not 0<=t-a.issued<420 or
            not all(isfinite(x) for x in (a.buy,a.fit,p.negative,p.spike)) or a.fit>=a.buy)
        if not preview:self.cache=a if market_valid else None
        if market_valid:end=min(end,p.soc_valid_until(),a.issued+420)
        threshold_cents = d.curtailment_threshold_aud_kwh * 100.0
        cap=10.0 if market_valid and a.fit * 100.0 >= threshold_cents else 0.0
        normal=Target('self',cap,d.pcs_kw,d.charge_kw,d.discharge_kw)
        # Confirmed market exceptions stay outside Vo/Va and take priority.
        if market_valid and a.buy<p.negative:
            return Target('grid',0.0,d.pcs_kw,d.charge_kw,0.0),'negative',end
        if market_valid and a.fit>=p.spike:
            if (p.spike_authorised and p.soc>max(p.floor,p.spike_floor) and
                (p.spike_headroom_kwh is None or p.spike_headroom_kwh>.03) and cap>0):
                return Target('sell',cap,d.pcs_kw,d.charge_kw,d.discharge_kw),'spike',end
            return normal,'spike protected',end
        if market_valid:
            if self.j.latch():return normal,'pending recovery',end
            manual=p.manual
            if manual in ('standby','charge_pv','export_pv'):
                if t>=p.manual_until:manual='auto'
                else:end=min(end,p.manual_until)
            if p.recovery or manual=='self':return normal,'self',end
            if manual=='standby':return Target('standby',cap,d.pcs_kw,d.charge_kw,d.discharge_kw),'standby',end
            if manual=='charge_pv':return Target('buy',0.0,d.pcs_kw,d.charge_kw,0.0),'charge PV',end
            if manual=='export_pv' and cap and p.soc>max(p.cutoff,p.floor):
                return Target('sell',cap,d.pcs_kw,d.charge_kw,d.discharge_kw),'manual export',end
            if manual!='auto':return safe
        cached=self.precomputed_vo
        using_precomputed=(cached is not None and cached.get('slot')==slot and
            cached.get('dispatch')==d and 0<=t-cached.get('at',0)<120)
        snapshot=(cached['snapshot'] if using_precomputed else
                  (self.forecast.snapshot(slot) if market_valid else
                   (self.forecast.physical_snapshot(slot) if hasattr(self.forecast,'physical_snapshot')
                    else self.forecast.snapshot(slot))))
        if not snapshot or instant(snapshot.get('as_of',''))!=slot:return safe
        meta=snapshot.get('forecast_metadata',{})
        if using_precomputed and market_valid:
            # Vo is price-independent and remains cached. Amber can publish a
            # revised future horizon between this precompute and confirmation,
            # so Va must consume the latest paired market rows on Vo's grid.
            # No provider snapshot/physical forecast is repeated here.
            latest_prices=()
            update_market=getattr(self.forecast,'amber_horizon_on_grid',None)
            if callable(update_market):
                try:latest_prices=update_market(snapshot.get('slots',()),a)
                except (KeyError,TypeError,ValueError,OverflowError,IndexError):
                    latest_prices=()
            meta=dict(meta,amber_intervals=list(latest_prices))
        if meta.get('pv_boundary')!='NET_AC' or meta.get('pv_measurement_boundary')!='NET_AC':return safe
        measurements=snapshot.get('measurements',{})
        preview_basis=[]
        try:
            soc=float(measurements['soc'])
            if not using_precomputed and abs(soc-p.soc)>1e-7:return safe
            rows=snapshot['slots']; prices=meta.get('amber_intervals',[])
            load_value=measurements.get('load_ac_kw')
            pv_value=measurements.get('pv_dc_kw')
            if preview and load_value is None and rows:
                load_value=rows[0]['load_ac_kw'];preview_basis.append('current load forecast (measured load unavailable)')
            if pv_value is None and rows:
                pv_value=rows[0]['pv_dc_kw'];preview_basis.append('current PV forecast (measured PV unavailable)')
            if using_precomputed:
                current_load=normalize_total_load_kw(float(rows[0]['load_ac_kw']),
                    auxiliary_w=d.auxiliary_load_w,includes_auxiliary=False)
                current_pv=require_net_plant_pv_kw(float(rows[0]['pv_dc_kw']),boundary='plant_net')
                preview_basis.append('physical Vo precomputed before the Amber boundary')
            else:
                current_load=normalize_total_load_kw(float(load_value),
                    auxiliary_w=d.auxiliary_load_w,includes_auxiliary=False)
                current_pv=require_net_plant_pv_kw(float(pv_value),boundary='plant_net')
            engine_slots=[]
            for i,row in enumerate(rows):
                st=instant(row['start']); imp=fit=None
                for price in prices:
                    a0=instant(price['start']);b0=instant(price['end'])
                    if a0<=st<b0:
                        imp=price.get('import_aud_kwh');fit=price.get('export_aud_kwh');break
                if i==0:
                    pv=current_pv;load=current_load
                    if market_valid:imp=a.buy;fit=a.fit;confirmed=True;fresh=True
                    else:imp=fit=None;confirmed=False;fresh=False
                else:
                    pv=require_net_plant_pv_kw(float(row['pv_dc_kw']),boundary='plant_net')
                    load=normalize_total_load_kw(float(row['load_ac_kw']),auxiliary_w=d.auxiliary_load_w,includes_auxiliary=False)
                    confirmed=False;fresh=imp is not None and fit is not None
                reserve=float(row['reserve_soc'])*d.capacity_kwh
                engine_slots.append(Slot(datetime.fromisoformat(row['start']),
                    max(1,int(round(float(row['duration_hours'])*60))),pv,load,
                    None if imp is None else float(imp)*100,
                    None if fit is None else float(fit)*100,confirmed,
                    price_fresh=fresh,telemetry_fresh=(i>0 or p.ready),reserve_kwh=reserve,
                    current_interval=(i==0)))
        except (KeyError,TypeError,ValueError,OverflowError):return safe
        next_start_at,next_end_at=self._cycle(engine_slots)
        if next_start_at is None:
            return normal,'neutral self-consumption; next PV start not covered',end
        # Resolve exact timestamp boundaries against the provider grid. The
        # PV detector owns the events; price-grid row counts cannot move them.
        next_pv_start=next((i for i,row in enumerate(engine_slots)
                            if row.start>=next_start_at),len(engine_slots))
        next_pv_end=(None if next_end_at is None else
                     next((i for i,row in enumerate(engine_slots)
                           if row.start>=next_end_at),len(engine_slots)))
        engine_plant=EnginePlant(d.capacity_kwh,p.soc*d.capacity_kwh,p.floor*d.capacity_kwh,
            d.charge_kw,d.discharge_kw,d.pcs_kw,d.site_import_kw,d.export_kw,
            d.eta_charge,d.eta_discharge,d.eta_grid_charge,1.0,d.wear_c_kwh,
            d.stored_sale_floor_c_kwh,threshold_cents,p.cutoff*100)
        cached_matches=(using_precomputed and abs(cached['soc']-p.soc)<=1e-7 and
                        abs(cached['floor']-p.floor)<=1e-7)
        if not market_valid:
            if cached_matches:plan=cached['plan']
            else:
                planned_evs,ev_schedule_complete=self._planned_ev_windows()
                plan=vo(engine_plant,engine_slots,next_pv_start=next_pv_start,next_pv_end=next_pv_end,
                        planned_evs=planned_evs,ev_schedule_complete=ev_schedule_complete,
                        q2_cycle_complete=self._q2_cycle_complete(engine_slots))
            details={'decision':None,'q1_kwh':plan.q1_firm_need.kwh,
                'q2_kwh':plan.q2_saleable_kwh,'q3_kwh':plan.q3_surplus_pv_kwh,
                'q4_kwh':plan.q4_next_cycle_saleable_kwh if getattr(plan,"q4_recovery_available",True) else None,
                'q4_status':'available' if getattr(plan,"q4_recovery_available",True) else 'unavailable',
                'q4_reason':getattr(plan,"q4_unavailable_reason",None),
                'issues':list(plan.issues),
                'q1_first_deficit':(getattr(plan.q1_firm_need,'earliest',None).isoformat()
                                    if getattr(plan.q1_firm_need,'earliest',None) else None),
                'q1_obligations':_q1_obligations(plan),
                'deadlines':{'q1':getattr(getattr(plan,'q1_firm_need',None),'deadline',None).isoformat()
                                 if getattr(getattr(plan,'q1_firm_need',None),'deadline',None) else None,
                             'q2':getattr(getattr(plan,'q2_availability',None),'deadline',None).isoformat()
                                 if getattr(getattr(plan,'q2_availability',None),'deadline',None) else None,
                             'q3':getattr(getattr(plan,'q3_availability',None),'deadline',None).isoformat()
                                 if getattr(getattr(plan,'q3_availability',None),'deadline',None) else None,
                             'q4':getattr(plan,'q4_deadline',None).isoformat()
                                 if getattr(plan,'q4_deadline',None) else None},
                'vo':{'status':'complete' if not plan.issues else 'invalid','issues':list(plan.issues)},
                'va':{'status':'unavailable','reason':'current confirmed Amber pair unavailable'},
                'basis_notes':preview_basis}
            if record:self.last_decision_record=details
            else:self.preview_decision_record=details
            return safe
        if cached_matches:
            plan=cached['plan'];decision=va(engine_plant,engine_slots,plan)
        else:
            planned_evs,ev_schedule_complete=self._planned_ev_windows()
            plan,decision=decide(engine_plant,engine_slots,next_pv_start=next_pv_start,
                                 next_pv_end=next_pv_end,planned_evs=planned_evs,
                                 ev_schedule_complete=ev_schedule_complete,
                                 q2_cycle_complete=self._q2_cycle_complete(engine_slots))
        stage_details={'vo':{'status':'complete' if not plan.issues else 'invalid','issues':list(plan.issues)},
                       'va':{'status':'complete' if decision.intent!=Intent.SAFE_FALLBACK else 'ineligible',
                             'reason':decision.reason_code},'basis_notes':preview_basis,
                       'q1_first_deficit':(getattr(plan.q1_firm_need,'earliest',None).isoformat()
                                           if getattr(plan.q1_firm_need,'earliest',None) else None),
                       'q1_obligations':_q1_obligations(plan),
                       'deadlines':{'q1':getattr(getattr(plan,'q1_firm_need',None),'deadline',None).isoformat()
                                        if getattr(getattr(plan,'q1_firm_need',None),'deadline',None) else None,
                                    'q2':getattr(getattr(plan,'q2_availability',None),'deadline',None).isoformat()
                                        if getattr(getattr(plan,'q2_availability',None),'deadline',None) else None,
                                    'q3':getattr(getattr(plan,'q3_availability',None),'deadline',None).isoformat()
                                        if getattr(getattr(plan,'q3_availability',None),'deadline',None) else None,
                                    'q4':getattr(plan,'q4_deadline',None).isoformat()
                                        if getattr(plan,'q4_deadline',None) else None}}
        if record:
            self.last_decision_record={'decision':asdict(decision),'q1_kwh':plan.q1_firm_need.kwh,
                'q2_kwh':plan.q2_saleable_kwh,'q3_kwh':plan.q3_surplus_pv_kwh,
                'q4_kwh':plan.q4_next_cycle_saleable_kwh if getattr(plan,"q4_recovery_available",True) else None,
                'q4_status':'available' if getattr(plan,"q4_recovery_available",True) else 'unavailable',
                'q4_reason':getattr(plan,"q4_unavailable_reason",None),
                'issues':list(plan.issues),**stage_details}
        else:
            self.preview_decision_record={'decision':asdict(decision),'q1_kwh':plan.q1_firm_need.kwh,
                'q2_kwh':plan.q2_saleable_kwh,'q3_kwh':plan.q3_surplus_pv_kwh,
                'q4_kwh':plan.q4_next_cycle_saleable_kwh if getattr(plan,"q4_recovery_available",True) else None,
                'q4_status':'available' if getattr(plan,"q4_recovery_available",True) else 'unavailable',
                'q4_reason':getattr(plan,"q4_unavailable_reason",None),
                'issues':list(plan.issues),
                'basis_notes':preview_basis,**stage_details}
        native=to_native_intent(decision,armed=True)
        if native.profile=='Maximum Self-consumption':
            target=Target('self',min(cap,native.export_limit_kw),d.pcs_kw,
                d.charge_kw if native.ess_charge_limit_kw is None else native.ess_charge_limit_kw,
                d.discharge_kw if native.ess_discharge_limit_kw is None else native.ess_discharge_limit_kw)
        elif native.profile=='Charging – PV First':
            # PCS capacity and ESS charge limit remain separate; executor applies existing site guard.
            target=Target('buy',0.0,min(d.pcs_kw,native.grid_import_limit_kw or d.pcs_kw),
                min(d.charge_kw,native.ess_charge_limit_kw or d.charge_kw),0.0)
        elif native.profile=='Discharging – PV First':
            target=Target('sell',min(cap,d.export_kw,native.export_limit_kw),d.pcs_kw,
                d.charge_kw,min(d.discharge_kw,native.ess_discharge_limit_kw or d.discharge_kw))
        else:return safe
        label={Intent.SELF_CONSUME:'SELF_CONSUME',Intent.SAFE_FALLBACK:'SAFE_FALLBACK',
               Intent.BUY:'BUY_NEEDED',Intent.SELL:'VALUE_EXPORT',Intent.RELEASE_PV:'DIRECT_PV_EXPORT',
               Intent.RATION_ESS:'RATION_ESS',Intent.REVIEW:'REVIEW'}[decision.intent]
        return target,label,end


class DispatchLoop:
    """Normal event-driven executor scheduler; safety monitoring is in heartbeat.py."""
    def __init__(self,controller):
        self.controller=controller
        self.due=0
    def poll(self,changed=False):
        c=self.controller
        now=c.clock()
        if changed or now>=self.due:
            self.due=min(now+15,(now//300+1)*300)
            c.tick()
            if c.armed: self.due=min(self.due,getattr(c,'expires',self.due))
        return self.due
