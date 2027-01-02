"""Independent 30-second safety heartbeat; never plans or dispatches economics."""
from __future__ import annotations
import threading
import time
from bisect import bisect_left


class IndependentHeartbeat(threading.Thread):
    DIAGNOSTIC_RETENTION_SECONDS=72*60*60

    def __init__(self, controller, *, period=30.0):
        super().__init__(name='tyn-safety-heartbeat', daemon=True)
        if period <= 0: raise ValueError('heartbeat period')
        self.controller=controller
        self.period=float(period)
        self.stop_event=threading.Event()
        self.critical_event=threading.Event()
        self.active_event=threading.Event()
        owner=getattr(controller,'owner',None)
        if (owner is None or getattr(owner,'arm_requested',False) or
                getattr(controller,'release_pending',False)):
            self.active_event.set()
        self.deadlines=[]
        self.scheduled_deadlines=[]
        self.periodic_lateness=[]
        self.executions=[]
        self.safe_verifications=[]
        self.missed=0
        self.last_error=None

    def request_check(self):
        # Critical events do not reset the fixed periodic deadline.
        if self.active_event.is_set():self.critical_event.set()

    def set_active(self,active):
        """Schedule checks only while ARM or an explicit SAFE release is live."""
        was_active=self.active_event.is_set()
        if active:self.active_event.set()
        else:self.active_event.clear()
        # Only wake on a scheduling-state transition. SAFE verification during
        # an already-active manual command must not enqueue a duplicate check
        # that races the command's just-published profile.
        if bool(active)!=was_active:self.critical_event.set()

    def stop(self, timeout=2.0):
        self.stop_event.set(); self.active_event.set(); self.critical_event.set()
        if self.is_alive(): self.join(timeout)
        return not self.is_alive()

    def run(self):
        deadline=time.monotonic()+self.period
        while not self.stop_event.is_set():
            if not self.active_event.is_set():
                self.critical_event.clear()
                # Park until ARM/release-pending or stop. active_event is set
                # by both transitions, so a signal between the check and wait
                # is retained by Event and cannot be lost.
                self.active_event.wait()
                if self.stop_event.is_set():break
                # Time spent deliberately paused in DISARM is not missed
                # heartbeat time. Start a fresh periodic interval on re-arm.
                deadline=time.monotonic()+self.period
                continue
            auth=getattr(self.controller,'authorization',None)
            expires=(min(getattr(auth,'expires_monotonic',0.0),
                         getattr(self.controller,'intent_deadline_mono',0.0))
                     if auth is not None and getattr(self.controller,'armed',False) else 0.0)
            wake_at=min(deadline,expires) if expires>0 else deadline
            wait=max(0.,wake_at-time.monotonic())
            event=self.critical_event.wait(wait)
            if event:
                self.critical_event.clear()
                if self.stop_event.is_set(): break
                if not self.active_event.is_set():continue
                self._check(periodic=False)
                # A safety check may have renewed a source-owned SOC lease.
                # Re-read the effective wake after that check so an already
                # handled old lease expiry cannot cause a duplicate pass.
                auth=getattr(self.controller,'authorization',None)
                expires=(min(getattr(auth,'expires_monotonic',0.0),
                             getattr(self.controller,'intent_deadline_mono',0.0))
                         if auth is not None and getattr(self.controller,'armed',False) else 0.0)
            now=time.monotonic()
            if expires>0 and now>=expires and now<deadline:
                if self.active_event.is_set():self._check(periodic=False)
            if now>=deadline:
                if self.active_event.is_set():
                    self._check(periodic=True,scheduled_deadline=deadline)
                deadline+=self.period
                now=time.monotonic()
                while deadline<=now and self.active_event.is_set():
                    self.missed+=1
                    deadline+=self.period

    def _check(self, *, periodic, scheduled_deadline=None):
        if not self.active_event.is_set():return
        started=time.monotonic()
        before=getattr(self.controller,'safety_verified_at',None)
        if periodic:
            self.scheduled_deadlines.append(float(scheduled_deadline)
                if scheduled_deadline is not None else started)
            self.deadlines.append(started)
            self.periodic_lateness.append(started-(float(scheduled_deadline)
                if scheduled_deadline is not None else started))
        try:self.controller.heartbeat_check(started)
        except BaseException as exc:self.last_error=type(exc).__name__
        finally:
            ended=time.monotonic()
            self.executions.append(ended)
            after=getattr(self.controller,'safety_verified_at',None)
            if (after is not None and after!=before and
                    not getattr(self.controller,'safety_pending',True)):
                self.safe_verifications.append({'verified_monotonic':float(after),
                    'observed_complete_monotonic':ended,
                    'reason':getattr(self.controller,'last_safety_cause',None)})
            self._prune_diagnostics(ended)

    def _prune_diagnostics(self, now):
        cutoff=float(now)-self.DIAGNOSTIC_RETENTION_SECONDS
        # The periodic series are parallel chronological arrays. Compute one
        # prefix from both clocks so their values remain aligned. If nothing
        # expired, avoid copying or walking any diagnostic history.
        periodic_expired=max(
            bisect_left(self.deadlines,cutoff),
            bisect_left(self.scheduled_deadlines,cutoff))
        if periodic_expired:
            del self.deadlines[:periodic_expired]
            del self.scheduled_deadlines[:periodic_expired]
            del self.periodic_lateness[:periodic_expired]

        executions_expired=bisect_left(self.executions,cutoff)
        if executions_expired:
            del self.executions[:executions_expired]

        # Both timestamps in a verification record must still be in-window.
        # The series is chronological by verification and completion time.
        verified_expired=bisect_left(
            self.safe_verifications,cutoff,
            key=lambda row:float(row['verified_monotonic']))
        completed_expired=bisect_left(
            self.safe_verifications,cutoff,
            key=lambda row:float(row['observed_complete_monotonic']))
        safe_expired=max(verified_expired,completed_expired)
        if safe_expired:
            del self.safe_verifications[:safe_expired]
