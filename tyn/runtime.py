"""Single-owner native host with injected provider and gateway boundaries."""
from datetime import datetime, timedelta, timezone
from dataclasses import replace
from host import Source,Policy,ROLES,value,stamp
from bridge import iso
from forecaster import ForecastInputs,Forecast
from executor import Controller,DispatchLoop,DispatchSettings,SAFE
from heartbeat import IndependentHeartbeat
from runtime_types import Fake,HA,Journal,validate,LIMIT
from services import Local,screen
from migration import dt,evening,num,compile_base,ac_assessment_day
import time
import logging

LOGGER=logging.getLogger('tyn.runtime')


def _operational_log(level, message, *args):
    # Diagnostics must never inhibit authority transitions, release or SAFE.
    # The production composition root additionally queues stdout I/O away
    # from the runtime and independent heartbeat threads.
    try:LOGGER.log(level,message,*args)
    except Exception:pass


def _log_number(value):
    """Format finite operational quantities, never raw entity payloads."""
    if type(value) not in (int,float):return 'unavailable'
    from math import isfinite
    return f'{value:.4f}' if isfinite(value) else 'unavailable'

READ='bom fallback dew humidity room ac energy'.split()
EXTRA='cycle_meter power_now ems battery_power'.split()
INVALID=(KeyError,TypeError,ValueError,OverflowError,RuntimeError,OSError)

class Peer:
    def __init__(self,t,states):
        self.t=t
        self.states=states
        self.inputs=set(states)
        self.listeners=0
        self.history={}
        self.forecasts={}
        self.requests=[]
    def subscribe(self):
        if self.listeners:raise RuntimeError('already subscribed')
        self.listeners=1
        return dict(self.states)
    def state(self,eid):return self.states[eid]
    def _request(self,verb,path,data):
        eid=data['entity_id']
        if (verb,path,data)!=('POST','/services/weather/get_forecasts?return_response',dict(entity_id=eid,type='hourly')) or eid not in ('weather.bom','weather.fallback'):raise PermissionError
        self.requests.append((eid,self.t))
        return {'service_response':{eid:{'forecast':self.forecasts.get(eid,[])}}}
    def stats(self,period,start,end):
        keys,units={'hour':(('home_ex_ev','ac'),('kW','kW')),'5minute':(('pv','soc'),('W','%'))}[period]
        if end>self.t:raise ValueError('unfinished')
        self.requests.append((period,start,end))
        result={}
        for key,unit in zip(keys,units):
            u,rows=self.history[key]
            if u!=unit:raise ValueError('statistics unit')
            result[key]=[x for x in rows if start<=stamp(x['start'])<end]
        return result

def eid(k):return ('weather.' if k in ('bom','fallback') else 'sensor.')+k

import fcntl,os,threading,sqlite3,copy,functools

def serial(fn):
    @functools.wraps(fn)
    def call(self,*args,**kwargs):
        with self.guard:
            self.check_owner()
            if self.dispatching:raise RuntimeError('dispatch in progress')
            return fn(self,*args,**kwargs)
    return call

class OwnedController(Controller):
    def arm(self):
        a=self.owner
        with a.guard:
            a.check_owner()
            if (a.dispatch is None or a.dispatching or not a.online or a.pending or a.unclaimed
                    or a.persistence_fault or 'recorder' in a.errors or 'sample' in a.errors):
                raise RuntimeError('not reconciled')
            if not self.safety_pending and self.safety_verified_at is not None:
                # Explicit arming may reconcile a recovered journal. This is
                # never part of SAFE execution and never happens automatically.
                try:self.j.mark(False,'safe verified')
                except sqlite3.Error:
                    a.persistence_fault=True
                    raise RuntimeError('persistence unavailable')
            a.preflight(True)
            try:
                a.j.set_arm_requested(True)
            except (sqlite3.Error,OSError):
                a.persistence_fault=True
                a.arm_requested=False
                self.armed=False
                self.safe_now('arm intent persistence failed')
                raise RuntimeError('operator arm intent could not be persisted')
            a.arm_requested=True
            a.release_complete=False
            a._manual_expiry_safe_boundary=False
            self.released=False
            self.release_pending=False
            super().arm()
            a.safety_heartbeat.set_active(True)
            a.arm_recovery_waiting=False
            a.arm_recovery_key=None
            _operational_log(logging.INFO,'authority_change at_utc=%s event=operator_arm_requested',
                datetime.now(timezone.utc).isoformat())
    def release(self):
        _operational_log(logging.INFO,'authority_change at_utc=%s event=operator_release_requested',
            datetime.now(timezone.utc).isoformat())
        return self.owner.safe(operator_release=True)

class Runtime:
    def __init__(self,peer,policy,inputs,seed,path=':memory:',device=None,dispatch=None,preview_dispatch=None):
        if not isinstance(peer,Peer) or (device is not None and not isinstance(device,(Fake,HA))):raise TypeError('unsupported device gateway')
        self.peer=peer
        if dispatch is not None and not isinstance(dispatch,DispatchSettings): raise TypeError('dispatch settings')
        if preview_dispatch is not None and not isinstance(preview_dispatch,DispatchSettings): raise TypeError('preview dispatch settings')
        self.dispatch=dispatch
        self.preview_dispatch=preview_dispatch
        self.preview={'status':'waiting','reason':'No successful native observation yet','read_only':True}
        self.preview_key=None
        self.timing={"advisory_published":None}
        self._last_cycle_log_signature=None
        self._last_vo_log_signature=None
        self._last_operational_log_key=None
        self._last_safe_log_key=None
        self._manual_expiry_safe_boundary=False
        self._last_wake_exception_key=None
        self.last_transaction_stage='idle'
        self.history_recovery_generation=0
        self.history_recovery_result=None
        self.history_recovery_started=False
        self.guard=threading.RLock()
        self.stream=threading.Lock()
        self.pending=self.dispatching=self.unclaimed=False
        self.arm_requested=False
        self.arm_recovery_waiting=False
        self.arm_recovery_key=None
        self.rearm_invalid_roles=set()
        self.persistence_fault=False
        self.pid=os.getpid()
        self.missing=None
        self.lease=None
        if path!=':memory:':
            self.lease=open(os.path.realpath(path)+'.owner','a')
            try:fcntl.flock(self.lease,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except OSError:
                self.lease.close()
                raise RuntimeError('runtime already owned')
        try:self._init(path,policy,inputs,seed,device)
        except BaseException:
            if hasattr(self,'j'):self.j.db.close()
            if self.lease:self.lease.close()
            raise
    def _init(self,path,policy,inputs,seed,device):
        peer=self.peer
        self.j=Journal(path)
        try:
            # A saved ARM is only a request to repeat ordinary startup
            # reconciliation. It never restores an authorization or target.
            self.arm_requested=self.j.arm_requested()
            self.release_complete=bool(not self.arm_requested and self.j.disarm_released())
        except (sqlite3.Error,ValueError,TypeError,OSError):
            # Missing/invalid persistence is fail-disarmed. Do not infer an
            # arm request from migrated settings or other application state.
            self.arm_requested=False
            self.release_complete=False
        if hasattr(peer,'attach'):peer.attach(self.j.db)
        self.source=Source(peer,{k:eid(k) for k in ROLES},policy,inputs,lambda:peer.t)
        # Optional native EV metering is read-only and remains independent of
        # the required plant/dispatch input set. Both bindings are optional as
        # a pair so existing installs keep their settings during upgrade.
        for role in ('ev_power','ev_energy','soc_liveness'):
            if role in getattr(peer,'ids',{}):self.source.ids[role]=eid(role)
        self.local=Local(self.j.db,self.source,seed)
        self.local.recorder_owned=True
        self.local.native=hasattr(peer,'record')
        self.local.bind({k:eid(k) for k in READ})
        self.source.ids.update({k:eid(k) for k in EXTRA})
        self.d=self.local.d
        # AC forecast override preferences use the legacy 09:00-to-09:00
        # Sydney assessment day. Old calendar-day markers lack enough source
        # time to prove that they survived the 09:00 reset, so clear those.
        assessment_day=ac_assessment_day(self.peer.t)
        manual_scope='sydney_09_assessment_v1'
        if ((self.local.l.get('manual_heat') or self.local.l.get('manual_cool')) and
                (self.local.l.get('manual_ac_scope')!=manual_scope or
                 self.local.l.get('manual_ac_day')!=assessment_day)):
            if self.local.l.get('manual_heat') or self.local.l.get('manual_cool') or self.local.l.get('manual_ac_day'):
                self.local.l.update(manual_heat=False,manual_cool=False,
                                    manual_ac_day=None,manual_ac_scope=None)
                self.local.save()
        # The daily profile query may run inside the observation transaction.
        # If a later optional recorder/observation stage rolls that transaction
        # back, the durable marker rolls back too. Keep a process-local guard so
        # an unchanged 7-day window is not re-read on every following wake.
        # A process restart may retry once if the prior attempt never committed;
        # normal successful commits persist the same marker across restarts.
        self.profile_attempt_day=self.d.get('profile_attempt_day')
        # This committed preference is restored from the one-time source snapshot;
        # it is not an active physical command and is cleared by its daily boundary.
        if 'sustain' not in self.d:self.d['sustain']=bool(self.local.l.get('sustain',False))
        # Manual selections are process-session authority. After every restart,
        # clear them so a persisted timer cannot re-arm a stale forced profile.
        self.d.pop('manual_mode',None)
        self.d.pop('manual_until',None)
        self.d.pop('bright',None)
        if not self.d.get('handover_checked'):
            self.d['handover_checked']=True
            # A cutover export must include the real start and cumulative meter.
            if seed.get('active') and seed.get('session_start') and seed.get('meter_baseline') is not None:
                self.d['handover']=[seed['session_start'],seed['meter_baseline']]
            self.local.save()
        self.ctrl=OwnedController(device or Fake(),self.j,lambda:peer.t,self.controller_observe,self.source,self.dispatch)
        self.ctrl.released=self.release_complete
        self.ctrl.owner=self
        self.ctrl.lock=self.guard
        self.beat=DispatchLoop(self.ctrl)
        self.ctrl.on_safe=self._safe_callback
        self.ctrl.on_journal=self._journal_callback
        self.safety_heartbeat=IndependentHeartbeat(self.ctrl,period=30.0)
        self.ctrl.on_authorization=lambda _record:self.safety_heartbeat.request_check()
        self.safety_heartbeat.set_active(bool(self.arm_requested or self.ctrl.release_pending))
        self.safety_heartbeat.start()
        self.online=False
        # The independent input watchdog must not treat a socket alone as a
        # healthy stream. A committed fresh runtime pass marks readiness.
        self.input_session_ready=False
        self.errors={}
        self._health_armed_since=None
        self._health_economic_paused=False
        self.count=0
        self.next=peer.t
        self.closed=False
    def _journal_callback(self,ok,dirty,phase):
        # Persistence cannot hold up SAFE; failed writes inhibit later arming.
        if ok:
            if not dirty:self.persistence_fault=False
        else:self.persistence_fault=True
    def _safe_callback(self,verified,reason):
        self.pending=not verified
        self.dispatching=False
        if 'manual profile expired' not in str(reason):
            self._manual_expiry_safe_boundary=False
        key=(bool(verified),str(reason))
        if key!=self._last_safe_log_key:
            _operational_log(logging.INFO,'safe_transition at_utc=%s verified=%s pending=%s reason=%s',
                datetime.now(timezone.utc).isoformat(),bool(verified),not bool(verified),str(reason))
            self._last_safe_log_key=key
        # A fresh confirmed market interval may require a SAFE boundary before
        # the same still-valid manual timer is re-evaluated. Other safety faults
        # revoke the timer immediately.
        preserve_manual=('market authority' in str(reason) or 'confirmed price interval' in str(reason))
        if 'manual profile expired' in str(reason):
            self.d['manual_mode']='auto';self.d.pop('manual_until',None)
            self._manual_expiry_safe_boundary=True
        elif not preserve_manual:
            self.d.pop('manual_mode',None);self.d.pop('manual_until',None)
        if verified:
            self.unclaimed=False
            self.errors.pop('release',None)
            self.errors.pop('takeover',None)
            if self.ctrl.release_pending is False and self.ctrl.released:
                self.release_complete=True
                try:self.j.mark_disarm_released()
                except (sqlite3.Error,OSError):
                    self.persistence_fault=True
                    self.errors['release_persistence']='operator release receipt unavailable'
                else:
                    self.errors.pop('release_persistence',None)
        else:self.errors['release']='SAFE_PENDING: '+str(reason)
        heartbeat=getattr(self,'safety_heartbeat',None)
        if heartbeat is not None:
            heartbeat.set_active(bool(self.arm_requested or self.ctrl.release_pending))
    def _log_vo_precompute(self):
        """Log the physical planning stage once per slot/status, not per wake."""
        try:
            trace=self.ctrl.timing.get('vo_precompute') or {}
            key=(trace.get('slot_start'),trace.get('status'))
            if key[0] is None or key==self._last_vo_log_signature:return
            self._last_vo_log_signature=key
            cached=self.ctrl.precomputed_vo or {}
            plan=cached.get('plan') if cached.get('slot')==stamp(key[0]) else None
            q1=getattr(getattr(plan,'q1_firm_need',None),'kwh',None)
            q4=(getattr(plan,'q4_next_cycle_saleable_kwh',None)
                if getattr(plan,'q4_recovery_available',False) else None)
            _operational_log(logging.INFO,
                'vo_precompute slot_utc=%s status=%s duration_ms=%s authority=%s '
                'q1_kwh=%s q2_kwh=%s q3_kwh=%s q4_kwh=%s',
                key[0],key[1],_log_number(trace.get('duration_ms')),
                'ARM' if self.arm_requested else 'DISARM',_log_number(q1),
                _log_number(getattr(plan,'q2_saleable_kwh',None)),
                _log_number(getattr(plan,'q3_surplus_pv_kwh',None)),_log_number(q4))
        except Exception:pass

    def _log_confirmed_cycle(self):
        """Emit one summary for a confirmed pair and each meaningful outcome change.

        The same market pair may have advisory, ARM/executor and DISARM
        results. Do not deduplicate those together. Quantities and timings can
        change on ordinary observation wakes; log them but do not use them as
        keys, so a stream of identical decisions cannot flood stdout.
        """
        try:
            p=self.source.observe();signal=p.signal
            if signal.confirmed is not True or signal.fault:return
            pair_signature=(int(signal.slot),float(signal.buy),float(signal.fit),
                       None if signal.issued is None else float(signal.issued))
            slot_utc=datetime.fromtimestamp(signal.slot,timezone.utc).isoformat()
            pair_trace=self.source.timing.get('confirmed_pair') or {}
            pair_at=pair_trace.get('pair_observed_at')
            try:pair_epoch=stamp(pair_at) if pair_at else None
            except (TypeError,ValueError,OverflowError):pair_epoch=None
            va=dict(self.ctrl.timing.get('va_resolve') or {})
            vo=dict(self.ctrl.timing.get('vo_precompute') or {})
            try:vo_slot=stamp(vo.get('slot_start')) if vo.get('slot_start') else None
            except (TypeError,ValueError,OverflowError):vo_slot=None
            precompute_status=vo.get('status','not_ready') if vo_slot is not None and int(vo_slot)==int(signal.slot) else 'not_ready_for_current_slot'
            try:va_slot=stamp(va.get('slot_start')) if va.get('slot_start') else None
            except (TypeError,ValueError,OverflowError):va_slot=None
            same_va_slot=va_slot is not None and int(va_slot)==int(signal.slot)
            va_status=va.get('status','not_resolved') if same_va_slot else 'not_resolved_for_current_slot'
            va_ms=va.get('duration_ms') if same_va_slot else None
            pair_to_va_ms=None
            if same_va_slot and pair_epoch is not None and va.get('started_at'):
                try:pair_to_va_ms=round(max(0.0,(stamp(va['started_at'])-pair_epoch)*1000.0),1)
                except (TypeError,ValueError,OverflowError):pass
            with self.ctrl.lock:
                target=self.ctrl.last_intended_target
                auth=self.ctrl.authorization
                manual_authority=self.ctrl.manual_authority
                armed=self.ctrl.armed
                pending=self.ctrl.safety_pending
                release_pending=self.ctrl.release_pending
                gate=self.ctrl.reason
                failure=self.ctrl.last_dispatch_error
                generation=self.ctrl.generation
                actual=dict(self.ctrl._readback_values)
                observed_at=self.ctrl._readback_at
            verified=bool(auth is not None and target is not None and auth.target==target and
                          auth.price_slot==signal.slot and auth.generation==generation and
                          self.arm_requested and armed and not pending)
            executed=self.ctrl.last_decision_snapshot()
            try:executed_slot=stamp(executed.get('slot_start')) if executed else None
            except (TypeError,ValueError,OverflowError):executed_slot=None
            # Keep a current-slot engine evaluation visible while operator ARM
            # is active even when its actuator gate/readback failed. Require the
            # latest executor timing to represent that executor result, not
            # a previous same-slot calculation superseded by a manual or
            # exceptional rule. A separately published read-only timing
            # cannot erase a current-slot failed executor decision.
            executor_timing_current=bool(same_va_slot and va.get('read_only') is False)
            manual_current=bool(self.arm_requested and manual_authority is not None)
            manual_verified=bool(manual_current and armed and not pending and target is not None and
                manual_authority.get('target')==target and manual_authority.get('generation')==generation)
            executor_current=bool(self.arm_requested and not manual_current and executed is not None and
                executed.get('read_only') is False and executed_slot==signal.slot and
                (not executor_timing_current or va_status=='vova_complete'))
            preview_current=bool(not self.arm_requested and same_va_slot and
                va.get('read_only') is True and self.preview_key and
                int(self.preview_key[0])==int(signal.slot))
            if manual_current:
                record={};decision_source='manual';va_status='not_evaluated_manual'
                pair_to_va_ms=va_ms=None
            elif executor_current:
                record=executed;decision_source='executor'
                # A preview published during ARM recovery can replace the
                # timing entry without replacing the executor decision. Keep
                # that current-slot evaluation, not the preview's duration.
                if not executor_timing_current:
                    va_status='vova_complete';pair_to_va_ms=va_ms=None
            elif preview_current:
                record=self.ctrl.preview_decision_record or {};decision_source='read_only_preview'
            elif self.arm_requested and (verified or (same_va_slot and va.get('read_only') is False)):
                # Exceptional and manual paths may bypass Vo/Va. The command
                # gate and readback still belong to the executor, not a preview.
                record={};decision_source='executor'
            else:
                record={};decision_source='none'
            record_decision=record.get('decision') or {}
            intent=getattr(record_decision.get('intent'),'value',record_decision.get('intent'))
            reason=record_decision.get('reason_code')
            vo_status=record.get('vo',{}).get('status','not_evaluated')
            # Do not confuse a missing precompute with a failed/absent actual Vo:
            # the resolver can legitimately calculate Vo and Va in one call.
            va_result=record.get('va',{}).get('status','not_evaluated')
            profile=(f'{target.mode}/export_{float(target.export):g}kW'
                     if self.arm_requested and target is not None else 'none')
            advisory=self.preview.get('target') or {} if preview_current else {}
            advisory_profile=(f'{advisory["mode"]}/export_{float(advisory["export_limit_kw"]):g}kW'
                              if 'mode' in advisory and 'export_limit_kw' in advisory else 'none')
            failure_type=str(failure).split(':',1)[0] if failure else None
            heartbeat_status=('active' if self.arm_requested or release_pending else 'skipped_disarmed')
            # Do not include command IDs, raw timings, or frequently renewed
            # quantities in the signature. An ARM/DISARM transition, resolved
            # decision, changed profile, fault, or new verification is material.
            # A small continuous setpoint change is not another decision log;
            # distinguish target modes and export enabled/disabled boundaries.
            actual_mode=(target.mode,bool(target.export)) if self.arm_requested and target is not None else None
            advisory_mode=(advisory.get('mode'),bool(advisory.get('export_limit_kw'))) if advisory else None
            signature=(pair_signature, bool(self.arm_requested), bool(armed),
                       decision_source,vo_status,va_result,intent,reason,gate,
                       actual_mode,advisory_mode,verified,manual_verified,failure_type,heartbeat_status)
            if signature==self._last_cycle_log_signature:return
            self._last_cycle_log_signature=signature
            # Report only cached actuator readbacks, never make another device
            # request for logging. DISARM deliberately claims no current match.
            rb_claimed=bool(self.arm_requested and observed_at is not None)
            rb_mode=actual.get('mode') if rb_claimed else None
            if rb_mode not in ('self','sell','grid','buy','standby'):rb_mode='unavailable'
            rb_observed=iso(float(observed_at)) if rb_claimed else 'unavailable'
            rb_values=[_log_number(actual.get(k)) if rb_claimed else 'unavailable'
                       for k in ('export','pcs','charge','discharge','backup')]
            _operational_log(logging.INFO,
                'confirmed_cycle slot_utc=%s import_aud_kwh=%.6f fit_aud_kwh=%.6f '
                'authority=%s armed=%s vo=%s vo_precompute=%s '
                'q1_kwh=%s q2_kwh=%s q3_kwh=%s q4_kwh=%s '
                'va=%s va_result=%s decision_source=%s va_intent=%s va_reason=%s '
                'va_quantity_kwh=%s pair_to_va_start_ms=%s va_compute_ms=%s '
                'executor_gate=%s profile=%s advisory_profile=%s verified=%s manual_verified=%s command_id=%s failure_type=%s '
                'readback_observed_utc=%s readback_mode=%s readback_export_kw=%s readback_pcs_kw=%s '
                'readback_charge_kw=%s readback_discharge_kw=%s readback_reserve_pct=%s heartbeat=%s',
                slot_utc,float(signal.buy),float(signal.fit),'ARM' if self.arm_requested else 'DISARM',
                armed,vo_status,precompute_status,
                *(_log_number(record.get(k)) for k in ('q1_kwh','q2_kwh','q3_kwh','q4_kwh')),
                va_status,va_result,decision_source,intent or 'unavailable',reason or 'none',
                _log_number(record_decision.get('quantity_kwh')),
                pair_to_va_ms if pair_to_va_ms is not None else 'unavailable',
                va_ms if va_ms is not None else 'unavailable',str(gate),profile,advisory_profile,verified,manual_verified,
                auth.command_id if verified else 'none',failure_type or 'none',
                rb_observed,rb_mode,*rb_values,heartbeat_status)
        except Exception as exc:
            # Logging is diagnostic only and must never affect a control pass.
            try:
                key=(type(exc).__name__,int(self.peer.t//300))
                if key!=self._last_wake_exception_key:
                    _operational_log(logging.INFO,'cycle_log_unavailable slot_epoch=%s exception_type=%s',key[1]*300,key[0])
                    self._last_wake_exception_key=key
            except Exception:pass
    def _log_operational_state(self):
        try:
            with self.ctrl.lock:
                key=(bool(self.ctrl.armed),bool(self.ctrl.safety_pending),str(self.ctrl.reason),
                     bool(self.pending),bool(self.persistence_fault),tuple(sorted(self.errors)))
            if key==self._last_operational_log_key:return
            self._last_operational_log_key=key
            _operational_log(logging.INFO,'runtime_state at_utc=%s armed=%s safety_pending=%s runtime_pending=%s persistence_fault=%s reason=%s error_categories=%s',
                datetime.now(timezone.utc).isoformat(),key[0],key[1],key[3],key[4],key[2],','.join(key[5]) or 'none')
        except Exception:pass
    def controller_observe(self):
        """Combine physical observations with the app-owned timed manual choice."""
        p=self.source.observe()
        return replace(p,manual=self.d.get('manual_mode','auto'),manual_until=float(self.d.get('manual_until',0.)))
    @serial
    def manual_dispatch(self,mode):
        if mode not in ('auto','self','standby','charge_pv','export_pv'):
            raise ValueError('manual mode')
        if not self.online or not self.arm_requested:
            raise RuntimeError('Manual dispatch blocked: explicit operator ARM is required.')
        if self.ctrl.released or self.ctrl.release_pending:
            raise RuntimeError('Manual dispatch blocked: explicit DISARM release is complete or pending.')
        if mode=='auto':
            if self.ctrl.manual_authority is not None or self.ctrl.armed:
                if not self.ctrl.safe_now('manual automatic selected',keep_armed_after_verified=True):
                    raise RuntimeError('Automatic selection blocked: SAFE readback is pending.')
            self.d['manual_until']=0.
            self.d['manual_mode']='auto'
            self.local.save()
            self._manual_expiry_safe_boundary=False
            _operational_log(logging.INFO,'manual_dispatch selected=auto gate=%s',self.ctrl.reason)
            return 0.0
        if mode in ('standby','charge_pv','export_pv'):
            if self.d.get('manual_mode')==mode and float(self.d.get('manual_until',0.))>self.peer.t:
                until=float(self.d['manual_until'])
            else:until=self.peer.t+600.
        else:until=0.
        self.ctrl.manual_select(mode,until)
        self.d['manual_until']=until
        self.d['manual_mode']=mode
        self.j.mark(True,'owned manual '+mode)
        self.local.save()
        self._manual_expiry_safe_boundary=False
        # This manual command is independent of confirmed market prices, so
        # retain its successful verification even when no cycle log exists.
        try:
            gate=self.ctrl.reason;verified='unavailable';rb_mode='unavailable';rb_export='unavailable'
            # Never wait for a diagnostic-only snapshot if independent SAFE
            # is holding the controller lock after a concurrent revocation.
            if self.ctrl.lock.acquire(blocking=False):
                try:
                    active=self.ctrl.manual_authority or {}
                    target=active.get('target')
                    # The independent safety thread may have already revoked
                    # the just-completed transition; report current state.
                    verified=bool(target is not None and self.arm_requested and self.ctrl.armed and
                        not self.ctrl.safety_pending and active.get('generation')==self.ctrl.generation)
                    if verified:
                        raw_mode=self.ctrl._readback_values.get('mode')
                        if raw_mode in ('self','sell','grid','buy','standby'):rb_mode=raw_mode
                        rb_export=_log_number(self.ctrl._readback_values.get('export'))
                    gate=self.ctrl.reason
                finally:self.ctrl.lock.release()
            _operational_log(logging.INFO,
                'manual_dispatch selected=%s gate=%s verified=%s readback_mode=%s readback_export_kw=%s',
                mode,gate,verified,rb_mode,rb_export)
        except Exception:pass
        # The regular runtime wake owns cycle logging and never asks the
        # gateway for new diagnostic reads here.
        return until
    @serial
    def temporary_ac_override(self,mode,enabled):
        if mode not in ('heat','cool','sustain') or type(enabled) is not bool:
            raise ValueError('AC override')
        t=self.peer.t;local=dt(t)
        boundary_hour=17 if mode=='sustain' else 9
        boundary=local.replace(hour=boundary_hour,minute=0,second=0,microsecond=0)
        if boundary.timestamp()<=t:boundary+=timedelta(days=1)
        until=boundary.timestamp()
        changes={'ac_manual_override_mode':'on' if enabled else 'off',
                 'ac_manual_override_until':until}
        if mode=='heat':changes['ac_heating_expected']=enabled
        elif mode=='cool':changes['ac_cooling_expected']=enabled
        else:
            changes['ac_sustain_expected']=enabled
            self.d['sustain']=enabled
        self.source.inputs=replace(self.source.inputs,**changes)
        self.local.l['manual_'+mode]=enabled
        if mode in ('heat','cool'):
            if enabled:
                self.local.l['manual_ac_day']=ac_assessment_day(t)
                self.local.l['manual_ac_scope']='sydney_09_assessment_v1'
            elif not (self.local.l.get('manual_heat') or self.local.l.get('manual_cool')):
                self.local.l['manual_ac_day']=None
                self.local.l['manual_ac_scope']=None
        if self.online:self.wake({})
        return until
    def check_owner(self):
        if self.closed or self.pid!=os.getpid() or (self.lease and self.lease.closed):
            raise RuntimeError('inactive owner')
    def preflight(self,arming=False):
        if arming and self.dispatch is None: raise RuntimeError('offline dispatch settings required')
        p=self.source.observe()
        if not (self.online and p.ready and p.remote and (p.grid=='off' or
                (p.grid=='on' and p.healthy and not p.locked))):
            raise RuntimeError('telemetry')
        for k in ('mode','backup',*LIMIT):
            x=self.ctrl.dev.read(k)
            validate(k,x)
            if arming and k=='mode' and x!='self':
                self.unclaimed=True
                raise RuntimeError('reconcile existing mode')
    @staticmethod
    def future_dated(row,now):
        if not row:return False
        # A future timestamp must be rejected before it can poison the cache.
        for field in ('last_updated','last_reported'):
            raw=row.get(field)
            if raw is not None and stamp(raw)>now:return True
        return False
    @staticmethod
    def regresses(row,prior,now=None):
        if not row or not prior:return False
        def times(x):
            return (stamp(x['last_updated']),stamp(x.get('last_reported') or x['last_updated']))
        new=times(row)
        if now is not None and any(x>now for x in new):return True
        return any(a<b for a,b in zip(new,times(prior)))
    @serial
    def connect(self, *, reconcile_safe=True):
        if self.closed or self.online:raise RuntimeError('lifecycle')
        self.input_session_ready=False
        states=self.peer.subscribe()
        self.source.cache={k:states.get(v) or {} for k,v in self.source.ids.items()}
        self.online=True
        if getattr(self,'profile_worker',None) is not None:self.profile_worker.new_connection()
        self.next=self.peer.t
        self.ctrl.armed=False
        self.ctrl.cache=None
        # Observe-only installs do not issue device writes. A verified handover
        # enters commissioning and performs the existing unconditional SAFE path.
        if reconcile_safe and not self.release_complete:
            self.safe()
        self._start_history_recovery()
        self.step(self.peer.t)
    def _start_history_recovery(self):
        """Fetch a short Recorder window off-lock; never delays SAFE or live readiness."""
        reader=getattr(self.peer,'recorder_history',None)
        if (reader is None or self.history_recovery_started or
                not getattr(getattr(self.peer,'core',None),'history_enabled',False)):
            return
        local=copy.deepcopy(self.local.l)
        raw=local.get('raw') or {};shaded=local.get('shaded') or {}
        checkpoint=min(raw.get('t',0) or 0,shaded.get('t',0) or 0)
        now=float(self.peer.t)
        from recorder_recovery import recovery_window,config_key
        window=recovery_window(checkpoint,now)
        geometry_reader=(getattr(self,'site_geometry_reader',None)
                         if None in (self.source.inputs.latitude_deg,self.source.inputs.longitude_deg) else None)
        if window is None and geometry_reader is None:return
        self.history_recovery_started=True
        self.history_recovery_generation+=1
        generation=self.history_recovery_generation
        inputs=self.source.inputs;settings=self.source.settings
        baseline=(copy.deepcopy(raw),copy.deepcopy(shaded))
        def worker():
            candidate=None
            frozen_inputs=inputs
            if geometry_reader is not None:
                # Zone metadata is optional. A temporary Core startup failure
                # must not permanently disable geometry-based recovery.
                location=geometry_reader()
                if location is not None:
                    with self.guard:
                        if generation!=self.history_recovery_generation or not self.online:return
                        if None in (self.source.inputs.latitude_deg,self.source.inputs.longitude_deg):
                            self.source.inputs=replace(self.source.inputs,latitude_deg=location[0],longitude_deg=location[1])
                            self.d['site_geometry_source']='zone.home'
                    frozen_inputs=replace(inputs,latitude_deg=location[0],longitude_deg=location[1])
            config=config_key(frozen_inputs,settings)
            if window is None:return
            start,end=window
            try:
                # A single bounded read for the maximum two-hour outage window.
                history=reader(('pv','soc','power_now','poll','running','grid','remote','field','ems','alarms'),start,end)
                from recorder_recovery import replay
                frozen=type('RecoverySource',(),{'inputs':frozen_inputs,'settings':settings})()
                candidate=replay(frozen,local,history,now)
            except Exception:
                # History is optional learning evidence. It cannot block normal
                # recovery or change the prior model when missing/malformed.
                candidate=None
            with self.guard:
                if generation==self.history_recovery_generation and self.online:
                    self.history_recovery_result=(generation,config,baseline,candidate)
        threading.Thread(target=worker,name='tyn-recorder-recovery',daemon=True).start()
    def _apply_history_recovery(self):
        pending=self.history_recovery_result
        if pending is None:return
        self.history_recovery_result=None
        generation,config,baseline,candidate=pending
        from recorder_recovery import config_key
        if (generation!=self.history_recovery_generation or candidate is None or
                config_key(self.source.inputs,self.source.settings)!=config):
            return
        # Unqualified live intervals may have advanced the examined marker
        # while the read was in flight. Reconcile them only when no qualified
        # evidence changed. Never overwrite newer qualified live observations.
        prior={}
        merged={}
        for index,key in enumerate(('raw','shaded')):
            current=self.local.l.get(key) or {}
            before=baseline[index]
            identity=('t','g','p','q','u','m','h')
            neither_qualified=(not before.get('t') and not current.get('t') and
                               not before.get('g') and not current.get('g') and
                               not before.get('m') and not current.get('m'))
            if not neither_qualified and any(current.get(k)!=before.get(k) for k in identity):return
            rec=dict(candidate[key])
            if current!=before:
                if current.get('e',current.get('t',0))<before.get('e',before.get('t',0)):return
                if any(current.get(k,0) for k in ('s','f','a','r')):return
                examined=current.get('e',current.get('t',0))
                if examined>rec.get('e',rec.get('t',0)):
                    rec.update(e=examined,s=0,f=0.,a=0.,r=0)
            prior[key]=copy.deepcopy(current)
            merged[key]=rec
        self.local.l.update(merged)
        try:
            self.local.save()
            self.errors.pop('learning_history',None)
        except (sqlite3.Error,OSError,ValueError):
            self.local.l.update(prior)
            try:self.local.db.rollback()
            except sqlite3.Error:pass
            self.errors['learning_history']='Recorder recovery could not be saved'
    @serial
    def safe(self,operator_release=False):
        # This entry point intentionally skips database, telemetry and health gates.
        if operator_release:
            self._manual_expiry_safe_boundary=False
            self.arm_requested=False
            self.arm_recovery_waiting=False
            self.arm_recovery_key=None
            try:self.j.set_arm_requested(False)
            except (sqlite3.Error,OSError):
                # SAFE proceeds regardless; prevent any same-process recovery.
                # Persistence fault remains visible and blocks later arm.
                self.persistence_fault=True
                _operational_log(logging.WARNING,'operator_intent_persist_failed event=explicit_disarm')
            self.d.pop('manual_mode',None);self.d.pop('manual_until',None)
        return self.ctrl.safe_now('runtime SAFE request',release_after_verified=operator_release)
    def gap(self,t):
        self.missing=t if self.missing is None else min(t,self.missing)
        try:
            self.peer.gap(self.missing)
            self.missing=None
        except sqlite3.Error:
            self.errors['recorder']='gap pending'
            try:self.j.db.rollback()
            except sqlite3.Error:pass
    @serial
    def disconnect(self):
        self.input_session_ready=False
        self._manual_expiry_safe_boundary=False
        # Connection outages are reported by the separate input watchdog.
        # Don't also report a fresh missed-cycle episode immediately after
        # reconnect before the executor has an ordinary economic grace period.
        self._health_armed_since=None
        self._health_economic_paused=True
        if getattr(self,'profile_worker',None) is not None:self.profile_worker.disconnected()
        # Release an active forced profile while its observed authority is still
        # available; on an outage, safe() records recovery pending and never
        # blind-writes. Clear session authority only after that attempt.
        if not self.ctrl.released and (self.ctrl.armed or self.pending or self.j.dirty()):
            self.safe()
        self.d.pop('manual_mode',None);self.d.pop('manual_until',None)
        # Clear process-local authority, but retain the durable operator
        # preference for an ordinary restart. Startup still SAFE-reconciles
        # before any fresh executor assessment.
        self.arm_recovery_waiting=False
        self.arm_recovery_key=None
        self.rearm_invalid_roles.clear()
        self.pending |= self.ctrl.armed
        self.ctrl.armed=False
        self.ctrl.cache=self.ctrl.sale_slot=None
        self.source.cache={}
        self.source.confirmed=None
        self.preview_key=None
        self.preview={'status':'unavailable','reason':'Native input stream disconnected; waiting for fresh observations','read_only':True}
        self.peer.listeners=0
        self.online=False
        self.history_recovery_generation+=1
        self.history_recovery_result=None
        self.history_recovery_started=False
        self.d.pop('bright',None)
        self.local.ev.pending=None
        self.d['ac'].pop('candidate',None)
        if self.local.native:self.gap(self.peer.t)
        try:self.local.save()
        except sqlite3.Error:
            self.errors['recorder']='save failed'
            try:self.j.db.rollback()
            except sqlite3.Error:pass
    def stop(self):
        with self.guard:
            if self.closed:return
            self.check_owner()
            if self.dispatching:raise RuntimeError('dispatch in progress')
            try:
                if self.online:
                    try:
                        if not self.ctrl.released and (self.ctrl.armed or self.pending or self.j.dirty()):self.safe()
                    finally:self.disconnect()
            finally:
                self.closed=True
                self.safety_heartbeat.stop()
                self.safety_heartbeat.join(timeout=3.0)
                self.ctrl.writer_owned=False
                self.ctrl.flush_journal()
                try:self.j.db.close()
                finally:
                    if self.lease:self.lease.close()
    def profile(self,t):
        end=dt(t).replace(hour=0,minute=0,second=0,microsecond=0)
        if dt(t).hour<4 or self.local.l.get('profile_window_end',0)>=end.timestamp():return
        attempt_day=end.date().isoformat()
        worker=getattr(self,'profile_worker',None)
        if worker is not None:
            # Production uses the configured HA Recorder, not the local
            # telemetry store. This call only checks/stages immutable results;
            # network and compilation are performed on the background worker.
            status,profile=worker.request((end-timedelta(days=7)).timestamp(),end.timestamp())
            if status=='pending':
                self.errors['profile']='waiting for authoritative Recorder means';return
            self.profile_attempt_day=attempt_day
            if status=='failed':
                self.errors['profile']='missing, invalid or misaligned authoritative Recorder means'
                if self.d.get('profile_attempt_day')!=attempt_day:
                    self.d['profile_attempt_day']=attempt_day;self.local.save()
                return
            # Keep the result staged until the profile date commits. If this
            # wake rolls back, the same validated result is applied next wake
            # without refetching or discarding the previously dated profile.
            self.d['profile_attempt_day']=attempt_day
            self.local.l.update(profile_kw=profile,profile_window_end=end.timestamp(),profile_as_of=t)
            self.local.profile()
            self.errors.pop('profile',None)
            self.local.save()
            return
        if self.profile_attempt_day==attempt_day:return
        # This is the legacy once-daily settled Recorder query, not a five
        # minute retry loop. Keep the prior complete profile if today's read
        # is incomplete; retry on the next scheduled day.
        self.profile_attempt_day=attempt_day
        self.d['profile_attempt_day']=attempt_day
        try:
            rows=self.peer.stats('hour',(end-timedelta(days=7)).timestamp(),end.timestamp())
            profile=compile_base(rows['home_ex_ev'],rows['ac'],end.timestamp())
            self.local.l.update(profile_kw=profile,profile_window_end=end.timestamp(),profile_as_of=t)
            self.local.profile()
            self.errors.pop('profile',None)
        except INVALID:self.errors['profile']='missing or misaligned hourly means'
        self.local.save()
    def learn(self,t):
        tick=int(t//300)*300
        if not 40<=t-tick<=60 or self.d.get('collected')==tick:return
        self.d['collected']=tick
        r=self.source.cache
        old=self.d.pop('obs',{})
        try:
            poll=stamp(r['poll']['state'])
            stats={}
            try:
                rows=self.peer.stats('5minute',tick-300,tick)
                for k,items in rows.items():
                    if len(items)!=1:raise ValueError
                    x=items[0]
                    stats[k]=dict(x,start=stamp(x['start']),end=stamp(x['end']))
            except INVALID:
                # Advance the learner on every aligned cycle. Missing or
                # incomplete recorder statistics reject this bin and let the
                # state machine decay/reset instead of silently skipping a
                # generation and aging it out.
                stats={}
            mode=r['ems']['state']
            result=screen(self.source,tick,poll,old,stats,mode)
            self.d['assessment']=result
            self.local.pv(tick,old,stats,mode)
            if result['reason']=='usable':self.errors.pop('learning',None)
            else:self.errors['learning']=result['reason']
        except INVALID:self.errors['learning']='missing statistics'
        try:
            poll=stamp(r['poll']['state'])
            j=stamp(r['power_now']['last_updated'])
            w=value(r['power_now'],'W')
            s=self.source.settings
            i=self.source.inputs
            if not (0<poll<=t and 0<=tick+45-j<=345 and w>=0 and r['field']['state']=='estimate'
                    and value(r['pv'],'W')>=0 and 0<=t-stamp(r['pv']['last_reported'])<=120):raise ValueError
            if s.pv_shading_enabled and not i.pv_shade_factors and None in (i.latitude_deg,i.longitude_deg):raise ValueError
            signal=self.source.observe().signal
            cap=(10 if signal.fit>=.01 else 0) if signal.confirmed and not signal.fault else -1
            self.d['obs']=dict(t=tick,p=poll,j=j,w=w,k=Forecast(i,s)._shade_factor(tick+150),
                q=int(s.pv_shading_enabled),u=int(s.pv_adaptive_enabled),v=True,g=t,pc=cap)
            self.errors.pop('issue',None)
        except INVALID:self.errors['issue']='unqualified source'
        self.local.save()
    def ac(self,t,manual):
        a=self.local
        d=self.d
        l=a.l
        now=dt(t)
        m=now.hour*60+now.minute
        day=str(now.date())
        r=self.source.cache
        def read(k,u):
            try:return value(r[k],u)
            except INVALID:return None
        if (read('pv','W') or 0)>200 and self.source.observe().ready:d.setdefault('bright',t)
        else:d.pop('bright',None)
        meter=read('cycle_meter','kWh')
        i=self.source.inputs
        change=False
        if 270<=m<600 and (m==570 or t-d.get('bright',t)>=600) and (meter or 0)>0 and t-d.get('cycle',0)>64800:
            d.update(cycle=t,ac_baseline=meter)
            l['continuation']=''
            if m<540:i=replace(i,ac_heating_expected=False,ac_cooling_expected=False)
            change=True
        if m>=540 and d.get('reset')!=day:
            active_assessment=(l.get('manual_ac_scope')=='sydney_09_assessment_v1' and
                               l.get('manual_ac_day')==day)
            preserve_heat=active_assessment and bool(l.get('manual_heat'))
            preserve_cool=active_assessment and bool(l.get('manual_cool'))
            if not active_assessment:
                l.update(manual_heat=False,manual_cool=False,manual_ac_day=None,
                         manual_ac_scope=None)
            # The legacy weather assessment resets non-overridden expectations
            # at 09:00. Keep the imported/user-latched values for this active
            # assessment day, including an explicit False (manual OFF).
            i=replace(i,
                      ac_heating_expected=i.ac_heating_expected if preserve_heat else False,
                      ac_cooling_expected=i.ac_cooling_expected if preserve_cool else False,
                      ac_manual_override_mode='none',ac_manual_override_until=0.)
            d['reset']=day
            change=True
        if m>=1020:
            d['sustain']=False
            if i.ac_sustain_expected:
                i=replace(i,ac_sustain_expected=False,
                          ac_manual_override_mode='none',ac_manual_override_until=0.)
        for k,v in manual.items():
            if type(v)!=bool or k not in ('heat','cool','sustain'):raise ValueError('AC choice')
            if k=='sustain':d[k]=v and m<1020
            else:
                l['manual_'+k]=True
                l['manual_ac_day']=ac_assessment_day(t)
                l['manual_ac_scope']='sydney_09_assessment_v1'
                i=replace(i,**{'ac_'+k+'ing_expected':v})
                change=True
        name=d['ac'].get('phase','Off')
        if 1020<=m<1140 and m%5==0 and not l.get('continuation') in ('Heating','Cooling') and (read('ac','kW') or 0)>.15 and name!='Off':
            l['continuation']='Heating' if name.startswith('Heating') else 'Cooling'
            change=True
        self.source.inputs=i
        if 540<=m<=1260 and d.get('weather_slot')!=t//1800:
            a.weather(a.roles)
            d['weather_slot']=t//1800
        elif change:
            i=evening(i,t,[],manual_heat=l['manual_heat'],manual_cool=l['manual_cool'],continuation=l['continuation'])
            self.source.inputs=i
            d['evening']={k:getattr(i,k) for k in ('ac_heating_expected','ac_cooling_expected','ac_intervals')}
        d['weather_hour']=int(t//3600)
    @serial
    def plan(self,start=None,end=None):
        """User-selected resolved plan times. No physical charger actions."""
        if start is None and end is None:
            self.source.inputs=replace(self.source.inputs,ev_plan_committed=False)
            self.d.pop('plan',None)
            self.d.pop('reminder',None)
        else:
            if not self.peer.t+180<=num(start)<num(end):raise ValueError('plan times')
            factor=num(self.local.l['factor'])
            amps=num(self.local.l['charger_a'])
            if amps<=0:raise ValueError('charge current')
            kw=round(min(7.3,amps*.24*(factor if .9<=factor<=1 else .97)),3)
            self.d['plan']=[start,end,kw]
            self.d.pop('reminder',None)
        self.sync_plan()
        self.local.save()
    def sync_plan(self):
        t=self.peer.t
        if 'plan' in self.d and self.d['plan'][1]<=t:
            _,end,_=self.d.pop('plan')
            if self.local.ev.active and self.local.ev.start<=end:
                self.d['reminder']=[end,self.local.ev.start]
        if 'plan' in self.d:
            a,b,w=self.d['plan']
            self.source.inputs=replace(self.source.inputs,ev_plan_committed=True,ev_plan_start=a,ev_plan_end=b,ev_plan_kw=w,ev_plan_expires_at=b)
        elif self.source.inputs.ev_plan_committed and self.source.inputs.ev_plan_end<=t:
            self.source.inputs=replace(self.source.inputs,ev_plan_committed=False)

    def _refresh_read_only_preview(self,t):
        before_key=self.preview_key;before_preview=id(self.preview)
        started=time.perf_counter_ns()
        try:
            result=self._refresh_read_only_preview_impl(t)
            return result
        finally:
            if self.preview_key!=before_key or id(self.preview)!=before_preview:
                self.timing['advisory_published']={
                    'published_at':iso(float(self.peer.t)),
                    'duration_ms':round((time.perf_counter_ns()-started)/1_000_000,3),
                    'status':self.preview.get('status','unavailable'),
                    'kind':self.preview.get('kind'),
                }

    def _refresh_read_only_preview_impl(self,t):
        """Evaluate the same pure Vo/Va resolver without creating authority."""
        if self.ctrl.armed:
            return
        if self.preview_dispatch is None:
            self.preview={'status':'unavailable','reason':'Preview settings unavailable','read_only':True}
            return
        try:
            plant=self.controller_observe()
            sig=plant.signal
            slot=int(t//300)*300
            observations=tuple((r,self.source.cache.get(r,{}).get('last_updated'),
                               self.source.cache.get(r,{}).get('last_reported'))
                for r in ('soc','buy','fit','poll','field','today','tomorrow','third'))
            key=(slot,observations,plant.observed,plant.soc,sig.slot,sig.issued,sig.buy,sig.fit,
                 self.source.inputs.observed_at,self.source.inputs.load_profile_as_of,
                 self.source.inputs.pv_issued_at,
                 self.source.inputs.ev_plan_committed,self.source.inputs.ev_plan_start,
                 self.source.inputs.ev_plan_end,self.source.inputs.ev_plan_kw,
                 self.source.inputs.ev_plan_expires_at,
                 self.preview_dispatch)
            if key==self.preview_key and t<float(self.preview.get('valid_until',0.)):return
            self.preview_key=key
            self.ctrl.preview_decision_record=None
            target,label,expires=self.ctrl.resolve(plant,t,slot,
                dispatch_override=self.preview_dispatch,record=False)
            details=self.ctrl.preview_decision_record
            physical_only=(label=='safe' and details is not None and
                details.get('vo',{}).get('status')=='complete' and
                details.get('va',{}).get('status')=='unavailable')
            if physical_only:
                self.preview={'status':'physical_only','kind':'vo_only',
                    'reason':'Physical Vo completed; Va is waiting for a current confirmed Amber pair',
                    'read_only':True,'valid_until':expires,
                    'target':{'mode':'self','export_limit_kw':0.0,
                    'charge_limit_kw':target.charge,'discharge_limit_kw':target.discharge},
                    'vo_va':details}
            elif label=='safe':
                reason=('Plant/SOC or confirmed price is not valid for a preview'
                        if not plant.ready or sig.confirmed is not True else
                        'Required forecast horizon or market coverage is unavailable')
                self.preview={'status':'unavailable','reason':reason,'read_only':True,
                              'valid_until':expires}
            else:
                self.preview={'status':'available','kind':'vova' if details is not None else 'exception',
                    'reason':label,'read_only':True,'valid_until':expires,
                    'target':{'mode':target.mode,'export_limit_kw':target.export,
                    'charge_limit_kw':target.charge,'discharge_limit_kw':target.discharge},
                    'vo_va':details}
        except (KeyError,TypeError,ValueError,OverflowError,RuntimeError):
            self.preview_key=None
            self.preview={'status':'unavailable','reason':'Current native inputs or forecast are incomplete','read_only':True}
    @serial
    def wake(self,manual):
        t=self.peer.t
        self._apply_history_recovery()
        manual_expired=bool(float(self.d.get('manual_until',0.)) and
                            t>=float(self.d['manual_until']))
        if manual_expired:
            self.d['manual_mode']='auto';self.d.pop('manual_until',None)
            self._manual_expiry_safe_boundary=True
        self.count+=1
        self.next=min(t+15,(t//15+1)*15)
        db=self.j.db
        saved=copy.deepcopy((self.d,self.local.ev))
        prior=self.source.inputs
        native=self.local.native
        self.local.batch=True
        stage='begin'
        try:
            if self.missing is not None:
                self.gap(t)
                if self.missing is not None:raise sqlite3.OperationalError('pending gap')
            db.execute('BEGIN IMMEDIATE')
            stage='sync_plan'
            self.sync_plan()
            stage='load_profile'
            self.profile(t)
            stage='learning'
            self._optional_stage('learning',lambda:self.learn(t))
            stage='ac_adjustor'
            self._optional_stage('climate',lambda:self.ac(t,manual))
            stage='ev_handover'
            if 'handover' in self.d:
                start,baseline=self.d['handover']
                r=self.source.cache
                ac=value(r['ac'],'kW')
                if not self.source.observe().ready or not 0<=t-stamp(r['ac']['last_reported'])<300:raise ValueError
                if 0<start<=t and baseline>=0 and value(r['load'],'W')/1000-ac>5.5:
                    self.local.ev.active=True
                    self.local.ev.start=start
                    self.local.ev.baseline=baseline
                    self.d['last_meter']=baseline
                del self.d['handover']
            stage='native_prepare'
            kwargs={}
            if self.local.native:
                def prepare_optional():kwargs.update(self.peer.prepare(self))
                self._optional_stage('native_optional_inputs',prepare_optional)
            stage='local_review'
            self._optional_stage('forecast_review',lambda:self.local.review(
                sustain=self.d.get('sustain',False),**kwargs))
            if self.local.native:
                stage='native_observation'
                self.peer.record(self)
                stage='elevated_bucket_read'
                buckets=self.peer.elevated_buckets()
                stage='elevated_detector'
                self._optional_stage('elevated',lambda:self.local.update_elevated(buckets,t))
            if 'reminder' in self.d and t>=self.d['reminder'][0]+300:
                stage='ev_reminder'
                end,start=self.d.pop('reminder')
                if (self.local.ev.active and self.local.ev.start==start and self.d.get('over')!=end and
                        (not self.local.native or self.peer.ev_power_current_available)):
                    self.d['events'].append(dict(kind='beyond_plan',at=t,start=start,kwh=self.d.get('energy'),elapsed=t-start))
                    self.d['events']=self.d['events'][-32:]
                    self.d['over']=end
                self.local.save()
            stage='commit'
            db.commit()
            self.last_transaction_stage='committed'
            stage='journal_flush'
            self.ctrl.flush_journal()
            self.errors.pop('sample',None)
            self.errors.pop('recorder',None)
            self.errors.pop('recorder_detail',None)
            # Reporting/notification side effects occur only after the source
            # and EV meter transaction is durable. They can never authorize
            # dispatch, block SAFE, or roll back physical observations.
            events=tuple(self.d.get('events',()))
            for notifier in (getattr(self,'notifier',None),getattr(self,'health_notifier',None)):
                if notifier is None:continue
                try:notifier.deliver(events,t);self.errors.pop('notifications',None)
                except Exception:self.errors['notifications']='unavailable'
            self._update_health_warnings(t)
            self.ctrl.mark_runtime_progress()
            self.input_session_ready=True
            self.errors.pop('input_stream',None)
            # Prepare the physical Vo result thirty seconds before the next
            # five-minute Amber boundary. Price arrival later triggers Va from
            # this result; the serial executor still performs every live guard.
            next_slot=(int(t//300)+1)*300
            if 25.0<=next_slot-t<=35.0:
                preview_settings=(self.preview_dispatch if not self.ctrl.armed else None)
                self.ctrl.precompute_vo(next_slot,dispatch_override=preview_settings)
                self._log_vo_precompute()
            if not self.ctrl.armed:
                self._refresh_read_only_preview(t)
            if self.persistence_fault and not self.ctrl.armed and not self.ctrl.safety_pending:
                # A completed transaction is the first point at which a prior
                # persistence outage may be reconciled. SAFE has already been
                # verified independently; this never restores old intent.
                self.j.mark(False,'safe verified')
                self.persistence_fault=False
        except INVALID+(sqlite3.Error,) as exc:
            try:db.rollback()
            except sqlite3.Error:pass
            self.local.climate_pruned_hour=None
            self.d,self.local.ev=saved
            self.local.d=self.d
            self.local.l=self.source.local_learning=self.d['local']
            self.source.inputs=prior
            self.local.ev.pending=None
            self.d['ac'].pop('candidate',None)
            if native:
                self.gap(t)
            self.errors['sample']='unavailable'
            # A preview is grounded in the last committed observation snapshot.
            # Once that transaction rolls back, revoke it immediately rather
            # than leave an earlier target looking current through its TTL.
            self.preview_key=None
            self.preview={'status':'unavailable',
                'reason':'Latest native observation transaction failed; waiting for fresh committed inputs',
                'read_only':True}
            if isinstance(exc,sqlite3.Error):
                self.errors['recorder']='observation rolled back'
                # Do not surface exception text, SQL or input values. The
                # category/code/stage are sufficient for safe diagnosis.
                self.errors['recorder_detail']={
                    'type':type(exc).__name__,
                    'name':getattr(exc,'sqlite_errorname',None),
                    'code':getattr(exc,'sqlite_errorcode',None),
                    'stage':stage,
                }
                self.last_transaction_stage=stage
                self.persistence_fault=True
            if self.ctrl.armed or self.pending:self.safe()
            exception_key=(stage,type(exc).__name__,int(t//300))
            if exception_key!=self._last_wake_exception_key:
                _operational_log(logging.INFO,'runtime_exception at_utc=%s stage=%s exception_type=%s',
                    datetime.fromtimestamp(t,timezone.utc).isoformat(),stage,type(exc).__name__)
                self._last_wake_exception_key=exception_key
            self._log_confirmed_cycle();self._log_operational_state()
            return
        finally:self.local.batch=False
        if self.pending:
            self.safe()
            self._log_confirmed_cycle();self._log_operational_state()
            return
        # Continue the observer pipeline above, but after a verified operator
        # DISARM do not let a stale timer boundary probe or reassert the device.
        if self.ctrl.released and not self.arm_requested:
            self._manual_expiry_safe_boundary=False
            self._log_confirmed_cycle();self._log_operational_state()
            return
        # A heartbeat may expire a manual timer asynchronously before this
        # runtime wake. Keep the verified SAFE transition as a full boundary:
        # this wake ingests inputs and reports normally, but cannot immediately
        # replace SAFE with automatic economics on the same expired timer.
        if self._manual_expiry_safe_boundary:
            if (self.ctrl.manual_authority is not None or
                    not self.ctrl._actual_matches_target(SAFE)):
                self.ctrl.safe_now('manual profile expired',keep_armed_after_verified=True)
            self._manual_expiry_safe_boundary=False
            self._log_confirmed_cycle();self._log_operational_state()
            return
        if not self.ctrl.armed:
            if not self.arm_requested:
                self._log_confirmed_cycle();self._log_operational_state()
                return
            if not self._restore_retained_arm(t):
                self._log_confirmed_cycle();self._log_operational_state()
                return
        try:
            self.dispatching=True
            self.beat.poll(True)
            self.next=min(self.next,self.beat.due if self.beat.due>t else self.next)
        except INVALID+(sqlite3.Error,):
            self.ctrl.armed=False
            self.pending=True
        finally:self.dispatching=False
        if self.pending:self.safe()
        self._log_confirmed_cycle();self._log_operational_state()

    def _optional_stage(self,name,call):
        """Isolate optional learning/adjustor failures from plant authority.

        Database errors still propagate to the fail-closed outer transaction.
        Other malformed optional inputs are quality errors; they cannot revoke
        operator authority or roll back already valid plant observations.
        """
        db=self.j.db
        before=(copy.deepcopy(self.d),copy.deepcopy(self.local.ev),self.source.inputs,
                copy.deepcopy(self.local.l))
        point='opt_'+name
        db.execute('SAVEPOINT '+point)
        try:call()
        except sqlite3.Error:
            db.execute('ROLLBACK TO '+point);db.execute('RELEASE '+point)
            self.local.climate_pruned_hour=None
            self.d,self.local.ev,self.source.inputs,self.local.l=before
            self.local.d=self.d;self.local.l=self.d['local'];self.source.local_learning=self.local.l
            raise
        except Exception as exc:
            db.execute('ROLLBACK TO '+point);db.execute('RELEASE '+point)
            self.local.climate_pruned_hour=None
            self.d,self.local.ev,self.source.inputs,self.local.l=before
            self.local.d=self.d;self.local.l=self.d['local'];self.source.local_learning=self.local.l
            self.errors[name]={'type':type(exc).__name__,'stage':name}
        else:
            db.execute('RELEASE '+point)
            self.errors.pop(name,None)

    def _update_health_warnings(self,t):
        monitor=getattr(self,'health_warnings',None)
        if monitor is None:return
        try:
            plant=self.source.observe()
            signal=plant.signal
            record=self.ctrl.last_decision_snapshot()
            if (isinstance(record,dict) and record.get('read_only') is False and
                    record.get('vo',{}).get('status')=='complete' and
                    record.get('va',{}).get('status') in ('complete','ineligible') and
                    record.get('slot_start') and record.get('completed_at')):
                try:
                    monitor.mark_vova_complete(stamp(record['slot_start']),stamp(record['completed_at']))
                except (TypeError,ValueError,OverflowError):pass
            manual=self.ctrl.manual_authority
            manual_valid=bool(manual is not None and self.ctrl.armed and
                (not manual['until'] or t<manual['until']) and
                self.ctrl._manual_guard_reason(manual['mode']) is None)
            expected_to_operate=bool(self.arm_requested and self.dispatch is not None and self.online and not self.closed and not manual_valid)
            if expected_to_operate:
                if self._health_armed_since is None:self._health_armed_since=float(t)
                last_success=monitor.last_vova_complete()
                last=max(float(self._health_armed_since),float(last_success[1]) if last_success else 0.)
            else:
                self._health_armed_since=None
                last=float(t)
            readback=self.ctrl.readback_snapshot()
            actual_mode=(readback.get('fields') or {}).get('mode')
            verified_safe=bool(not self.ctrl.safety_pending and self.ctrl.reason=='SAFE_VERIFIED' and actual_mode=='self')
            forced=actual_mode in {'buy','sell','grid'}
            current_price=bool(signal.confirmed is True and not signal.fault and
                signal.slot==int(t//300)*300 and signal.issued is not None and 0<=t-signal.issued<420)
            reason=str(self.ctrl.reason or '')
            try:reserve_recovery=reason=='reserve recovery' and self.j.latch() and self.ctrl.last_intended_target is not None
            except sqlite3.Error:reserve_recovery=False
            invalid_dispatch_authority=bool(not manual_valid and (
                not self.online or not self.ctrl.writer_owned or not self.ctrl.armed or
                self.ctrl.safety_pending or not plant.remote or plant.grid=='unknown' or
                not plant.healthy or not current_price or manual is not None))
            conditions={
                'arm_or_authority_loss':bool(self.arm_requested and self.online and self.input_session_ready and
                    (not self.ctrl.writer_owned or
                     (not self.ctrl.armed and not verified_safe and not self.ctrl.safety_pending))),
                'forced_dispatch_during_authority_failure':bool(forced and invalid_dispatch_authority and not self.ctrl.released),
                'command_readback_safe_or_release_failure':bool(self.ctrl.safety_pending or
                    self.errors.get('release') or self.ctrl.last_dispatch_error),
                'vo_va_not_completed':bool(expected_to_operate and t-last>=600),
                'reserve_recovery_outstanding':bool(reserve_recovery),
                'settings_or_persistence_failure':bool(self.persistence_fault or
                    'settings' in self.errors or 'recorder' in self.errors),
            }
            # Intentional valid manual control pauses economic expectation;
            # it is not proof a previously missed economic cycle recovered.
            if manual_valid:
                self._health_economic_paused=True
                conditions.pop('vo_va_not_completed',None)
            elif expected_to_operate and self._health_economic_paused:
                if last_success and last_success[1]>=self._health_armed_since:
                    self._health_economic_paused=False
                elif t-last<600:
                    conditions.pop('vo_va_not_completed',None)
            elif not expected_to_operate:self._health_economic_paused=False
            events=monitor.update(conditions, t, {
                'forced_dispatch_during_authority_failure':60.,
                'command_readback_safe_or_release_failure':30.})
            for event in events:
                _operational_log(logging.WARNING,'health_transition at_utc=%s category=%s active=%s kind=%s',
                    datetime.fromtimestamp(t,timezone.utc).isoformat(),event['category'],
                    event['kind']!='health_recovery',event['kind'])
        except Exception as exc:
            key=type(exc).__name__
            if self.errors.get('health_warnings')!=key:
                self.errors['health_warnings']=key

    def _arm_recovery_fingerprint(self,t):
        """Semantic state key: repeated identical invalid reports coalesce."""
        try:p=self.source.observe()
        except Exception:p=None
        if p is None:
            plant=None
        else:
            s=p.signal
            plant=(p.ready,p.remote,p.grid,p.healthy,p.locked,p.schedule_valid,
                   s.slot,s.confirmed,s.fault,s.polling,s.duration,s.buy,s.fit)
        return (self.online,self.ctrl.writer_owned,self.persistence_fault,
                self.j.dirty(),tuple(sorted(self.errors.items())),
                tuple(sorted(self.rearm_invalid_roles)),plant)

    def _restore_retained_arm(self,t):
        """After a transient fault, re-arm once from verified SAFE and fresh inputs.

        This preserves only a prior explicit operator request. It cannot create
        authority after startup, disconnect, ownership loss, or explicit release.
        """
        if not self.arm_requested or self.ctrl.armed:return self.ctrl.armed
        # Observe-only startup must never convert a stored preference into
        # control authority. It remains a preference until an explicitly
        # configured control runtime performs the normal SAFE-first gates.
        if self.dispatch is None:return False
        if (self.pid!=os.getpid() or (self.lease is not None and self.lease.closed) or
                not self.ctrl.writer_owned):
            self.arm_requested=False
            self.arm_recovery_waiting=False
            self.arm_recovery_key=None
            return False
        key=self._arm_recovery_fingerprint(t)
        if self.arm_recovery_waiting and key==self.arm_recovery_key:
            return False
        try:
            # Re-run the ordered ownership/telemetry/equipment/persistence gates.
            # A valid fresh paired current price is also required before issuing
            # a new executor generation; estimated or stale prices stay SAFE.
            if (self.pending or self.ctrl.safety_pending or self.persistence_fault or
                    self.j.dirty() or self.rearm_invalid_roles or
                    'recorder' in self.errors or 'sample' in self.errors):
                raise RuntimeError('recovery prerequisites pending')
            self.preflight(True)
            p=self.source.observe()
            s=p.signal
            slot=int(t//300)*300
            if not (p.ready and p.remote and p.grid=='on' and p.healthy and not p.locked and
                    s.confirmed is True and not s.fault and s.polling and s.slot==slot and
                    s.duration==300 and s.issued is not None and 0<=t-s.issued<420 and
                    s.fit<s.buy):
                raise RuntimeError('fresh paired market authority unavailable')
            # SAFE readback is freshly verified before Controller.arm() performs
            # its own conditions and the ordinary executor performs the full
            # independent decision validation.
            if not self.ctrl.safe_now('retained operator arm re-evaluation'):
                raise RuntimeError('SAFE readback unavailable')
            self.ctrl.arm()
            self.arm_recovery_waiting=False
            self.arm_recovery_key=None
            return True
        except INVALID+(sqlite3.Error,RuntimeError):
            self.arm_recovery_waiting=True
            self.arm_recovery_key=self._arm_recovery_fingerprint(t)
            return False
    @serial
    def step(self,t,changes=(),manual=None):
        if self.closed or t<self.peer.t:raise ValueError('invalid clock')
        while self.online and self.next<t:
            self.peer.t=self.next
            self.wake({})
        self.peer.t=t
        changed=False
        critical=False
        for k,row in changes:
            key=self.source.ids[k]
            prior=self.peer.states.get(key)
            prior_soc_status=(self.source.telemetry_status().get('soc',{})
                              if k in ('battery_power','soc_liveness') and self.online else {})
            try:
                if row and self.future_dated(row,t):
                    # A rejected future report invalidates that role's current
                    # authority until a genuine non-future report for the same
                    # role arrives. Preserve the operator request separately.
                    if k in {'soc','remote','grid','running','alarms','backup','buy','fit','api'}:
                        self.rearm_invalid_roles.add(k)
                        if self.ctrl.armed:self.ctrl.safe_now('future-dated safety/market telemetry update')
                    else:
                        self.errors['optional_'+k]='future-dated optional input ignored'
                    continue
                if self.regresses(row,prior,t):continue
            except INVALID:row={}
            if row:self.rearm_invalid_roles.discard(k)
            self.peer.states[key]=row or {}
            if self.online:self.source.cache[k]=row or {}
            if k in ('battery_power','soc_liveness'):
                # Ordinary proxy refreshes are not safety events or planning
                # inputs. Wake only when SOC proxy qualification is actually
                # lost (safety) or restored (one fresh re-evaluation).
                soc_status=self.source.telemetry_status().get('soc',{}) if self.online else {}
                was_fresh=bool(prior_soc_status.get('dispatch_fresh'))
                is_fresh=bool(soc_status.get('dispatch_fresh'))
                if was_fresh!=is_fresh:changed=True
                if was_fresh and not is_fresh:critical=True
            else:
                changed=True
                if k in ('remote','grid','running','alarms','backup','buy','fit','api','soc'):
                    critical=True
        if critical and self.online:self.safety_heartbeat.request_check()
        if self.online and (changed or manual or self.next<=t):self.wake(manual or {})

def row(t,x,u='',**attrs):
    return dict(state=str(x),last_updated=iso(t),last_reported=iso(t),attributes=dict(unit_of_measurement=u,**attrs))

def frames(t,load=1200,energy=1,ac=0,fit=.08,estimate=False):
    slot=int(t//300)*300
    def leg(x):
        return row(t,x,'$/kWh',start_time=iso(slot),end_time=iso(slot+300),estimate=estimate,
            data_source='polling',forecast=[dict(time=iso(slot+j),value=x) for j in (0,300,600,2400,4200)])
    return dict(load=row(t,load,'W'),energy=row(t,energy,'kWh'),ac=row(t,ac,'kW'),
        pv=row(t,1200,'W'),soc=row(t,70,'%'),power_now=row(t,2000,'W'),buy=leg(1.2 if fit>=1.0 else .3),fit=leg(fit))

def example_inputs(t):
    states=dict(remote=row(t,'on'),ems=row(t,'Remote EMS'),grid=row(t,'On Grid'),backup=row(t,15,'%'),
        running=row(t,'Normal'),alarms=row(t,'No Alarm'),api=row(t,'OK'),field=row(t,'estimate'),
        poll=row(t,iso(t-1800)),cycle_meter=row(t,50,'kWh'),room=row(t,25,'°C'),humidity=row(t,70,'%'),
        dew=row(t,16,'°C'),battery_power={},**frames(t))
    for k in ('bom','fallback'):states[k]=row(t,'clear',temperature_unit='°C',temperature=24)
    for j,k in enumerate(('today','tomorrow','third')):
        states[k]=row(t,10,dataCorrect=True,detailedForecast=[dict(period_start=iso(t-600+(j*48+n)*1800),pv_estimate=1.) for n in range(48)])
    peer=Peer(t,{eid(k):r for k,r in states.items()})
    seed=dict(shade=False,adaptive=True,raw={},shaded={},manual_heat=False,manual_cool=False,continuation='',charger_a=30,factor=.97)
    return (peer,Policy(((720,.15),(1380,.10),(300,.05)),True,.24,-.01,1.),
        ForecastInputs(t,.5,0.,(),(.4,)*24,t-7200),seed)

def example(t,path=':memory:',device=None):
    return Runtime(*example_inputs(t),path,device)

if __name__=='__main__':
    start=int(stamp('2026-12-04T12:00:00+11:00'))
    app=example(start)
    try:
        app.connect()
        print('offline, armed:',app.ctrl.armed,'forecast available:',bool(app.source.snapshot(start)))
        app.ctrl.arm()
        app.step(start+15,frames(start+15).items())
        print('simulated decision:',app.ctrl.reason)
        app.step(start+30,frames(start+30,fit=1.1).items())
        print('simulated exception:',app.ctrl.reason,'input flags:',app.errors)
    finally:app.stop()
