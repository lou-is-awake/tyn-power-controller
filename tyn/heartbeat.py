"""Independent 30-second safety heartbeat; never plans or dispatches economics."""
from __future__ import annotations
import threading
import time


class IndependentHeartbeat(threading.Thread):
    def __init__(self, controller, *, period=30.0):
        super().__init__(name='tyn-safety-heartbeat', daemon=True)
        if period <= 0: raise ValueError('heartbeat period')
        self.controller=controller
        self.period=float(period)
        self.stop_event=threading.Event()
        self.critical_event=threading.Event()
        self.deadlines=[]
        self.scheduled_deadlines=[]
        self.periodic_lateness=[]
        self.executions=[]
        self.safe_verifications=[]
        self.missed=0
        self.last_error=None

    def request_check(self):
        # Critical events do not reset the fixed periodic deadline.
        self.critical_event.set()

    def stop(self, timeout=2.0):
        self.stop_event.set(); self.critical_event.set()
        if self.is_alive(): self.join(timeout)
        return not self.is_alive()

    def run(self):
        deadline=time.monotonic()+self.period
        while not self.stop_event.is_set():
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
                self._check(periodic=False)
            if now>=deadline:
                self.scheduled_deadlines.append(deadline)
                self._check(periodic=True,scheduled_deadline=deadline)
                deadline+=self.period
                now=time.monotonic()
                while deadline<=now:
                    self.missed+=1
                    deadline+=self.period

    def _check(self, *, periodic, scheduled_deadline=None):
        started=time.monotonic()
        before=getattr(self.controller,'safety_verified_at',None)
        if periodic:
            self.deadlines.append(started)
            self.periodic_lateness.append(started-float(scheduled_deadline))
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
