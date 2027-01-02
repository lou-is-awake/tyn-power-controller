"""Home Assistant App composition root. All physical calls use the Supervisor API."""
from __future__ import annotations
import http.client, json, logging, os, signal, sys, threading, time
import logging.handlers, queue
from math import isfinite
from pathlib import Path
from runtime import Peer
from native import Ingest, NATIVE, REQUIRED_NATIVE, mapping, eid
from transport import Supervisor,CoreUnavailable
from executor import DispatchSettings
from dashboard import make_server
from host import Policy, migrate as migrate_policy
from forecaster import ForecastInputs
from migration import import_local,load_startup_migration,local_timestamp
from notifications import Notifier,HealthWarnings,InputHealthWatchdog
from services import AuthoritativeProfile

INPUT_KEYS = set(REQUIRED_NATIVE)
CONTROL_KEYS = {'mode','export','pcs','charge','discharge','backup'}
LEGACY_KEYS = {
    'a_start','a_reserve','b_start','b_reserve','c_start','c_reserve',
    'glide','cutoff','negative','spike','evening','heating','cooling',
    'ev','ev_start','ev_end','ev_kw','profile','shade','adaptive','shaded',
    'raw','observed','amps','factor','active','meter','session_start',
    'session_energy','continuation','phase','sustain','elevated_event',
    'ev_target_soc','ev_start_soc','ev_duration','ev_energy_per_soc','ev_method','ev_start_time'
}
OPTIONAL_LEGACY_KEYS = {'manual_heat','manual_cool'}
DEFAULTS = {
    'capacity_kwh':32.24, 'charge_kw':16.8, 'discharge_kw':19.2,
    'pcs_kw':12.0, 'site_import_kw':12.0, 'export_kw':10.0,
    'eta_charge':.98, 'eta_grid_charge':.98,
    'eta_discharge':.9934693877551021, 'auxiliary_load_w':91.4,
    'curtailment_threshold_aud_kwh':.01,
}

def _json_map(value, name):
    if isinstance(value,str): value=json.loads(value or '{}')
    if not isinstance(value,dict) or any(not isinstance(k,str) or not isinstance(v,str) for k,v in value.items()):
        raise ValueError(name+' must be a JSON object of string aliases')
    return value

def parse_options(options):
    mode=options.get('app_mode','observe_only')
    if mode not in {'observe_only','commissioning'}: raise ValueError('app_mode')
    handed=options.get('ownership_handover_verified',False)
    if type(handed) is not bool: raise ValueError('ownership_handover_verified')
    native=_json_map(options.get('native_bindings','{}'),'native_bindings')
    control=_json_map(options.get('control_bindings','{}'),'control_bindings')
    legacy=_json_map(options.get('legacy_bindings','{}'),'legacy_bindings')
    profile_seed=options.get('profile_seed','{}')
    if not isinstance(profile_seed,str) or len(profile_seed)>20000:
        raise ValueError('profile_seed must be a JSON string no larger than 20000 characters')
    if profile_seed.strip() not in ('','{}'):
        # Validate structure before opening a runtime or making any API request.
        from migration import validate_profile_seed
        validate_profile_seed(profile_seed)
    ev_reporting=options.get('ev_reporting_enabled',False)
    legacy_retired=options.get('legacy_notifications_retired',False)
    health_notifications=options.get('health_notifications_enabled',True)
    reminder=options.get('health_fault_reminder_minutes',30)
    if type(reminder) is not int or not 30<=reminder<=1440:raise ValueError('health fault reminder minutes must be 30–1440')
    notify_service=options.get('notify_service','')
    notify_target_kind=options.get('notify_target_kind','entity')
    if (type(ev_reporting) is not bool or type(legacy_retired) is not bool or
            type(health_notifications) is not bool):
        raise ValueError('reporting options must be booleans')
    if not isinstance(notify_service,str):raise ValueError('notify_service')
    if not isinstance(notify_target_kind,str) or notify_target_kind not in {'entity','service'}:
        raise ValueError('notify_target_kind must be entity or service')
    if notify_service and not __import__('re').fullmatch(r'notify\.[a-z0-9_]+',notify_service):
        raise ValueError('notify_service must be one notify service alias')
    if legacy_retired and not notify_service:raise ValueError('notify_service required after legacy notifications are retired')
    if not INPUT_KEYS<=set(native) or set(native)-set(NATIVE):
        missing=','.join(sorted(INPUT_KEYS-set(native))) or 'none'
        extra=','.join(sorted(set(native)-set(NATIVE))) or 'none'
        raise ValueError('native_bindings incomplete: missing ['+missing+']; extra ['+extra+']; use the generic sample and replace every required alias')
    native=mapping(native)
    if legacy and (not LEGACY_KEYS<=set(legacy) or set(legacy)-LEGACY_KEYS not in (set(),OPTIONAL_LEGACY_KEYS)):
        missing=','.join(sorted(LEGACY_KEYS-set(legacy))) or 'none'
        extra=','.join(sorted(set(legacy)-LEGACY_KEYS)) or 'none'
        raise ValueError('legacy_bindings incomplete: missing ['+missing+']; extra ['+extra+']; include both optional manual AC aliases together or neither')
    if len(set(legacy.values()))!=len(legacy):
        raise ValueError('legacy_bindings aliases must be unique')
    if any(not __import__('re').fullmatch(r'[a-z_]+\.[a-z0-9_]+',v) for v in legacy.values()):
        raise ValueError('legacy_bindings must contain entity aliases')
    if set(legacy.values()) & set(native.values()):
        raise ValueError('legacy migration aliases cannot overlap native runtime aliases')
    enabled=mode=='commissioning' and handed
    if mode=='commissioning' and not handed: raise PermissionError('verified ownership handover required')
    if enabled and set(control)!=CONTROL_KEYS: raise ValueError('control_bindings must define mode, export, pcs, charge, discharge, and backup')
    if not enabled and control and set(control)!=CONTROL_KEYS: raise ValueError('control_bindings schema')
    if enabled:
        if control['backup'] != native['backup']:
            raise ValueError('control backup must be the same entity as native backup readback')
        other_controls={v for k,v in control.items() if k!='backup'}
        if other_controls & set(native.values()):
            raise ValueError('control targets cannot overlap provider inputs except backup readback')
    if (ev_reporting or legacy_retired) and not enabled:
        raise PermissionError('reporting requires verified commissioning handover')
    return native, control if enabled else {}, enabled, legacy, ev_reporting, legacy_retired, health_notifications, notify_service, notify_target_kind

def dispatch_settings():
    return DispatchSettings(**DEFAULTS)

def fresh_start_seed():
    """Private, inert first-start state for an upstream-only installation.

    Policy values below are the already-established defaults.  Learned PV and
    load state is deliberately empty; profile completeness remains zero until
    the native recorder path has collected a complete qualifying history.
    This seed contains preferences and calibration defaults only, never device
    authority, a manual command, or a claim that a model has been trained.
    """
    from elevated import import_state
    policy={'blocks':((0,.10),(450,.10),(1020,.10)), 'glide':False,
            'cutoff':.20, 'negative':-.01, 'spike':1.0}
    local={
        'profile_kw':(0.0,)*24, 'profile_as_of':None, 'profile_window_end':0.0,
        'shade':False, 'adaptive':False, 'raw':{}, 'shaded':{}, 'observation':{},
        # Existing dashboard defaults only; these are settings, not learned
        # measurements. EV planning remains available without a meter.
        'charger_a':26.0, 'factor':.97, 'active':False, 'meter_baseline':0.0,
        'continuation':'', 'phase':'Off', 'sustain':False,
        'elevated_event':import_state({}),
        'ev_target_soc':80.0, 'ev_start_soc':20.0, 'ev_duration_hours':3.0,
        'ev_energy_per_soc_kwh':1.25, 'kwh_per_soc':1.25,
        'ev_plan_method':'SOC', 'ev_plan_start_time':'immediate',
        'manual_heat':False, 'manual_cool':False, 'manual_ac_day':None,
        'manual_ac_scope':None,
        'session_start':0.0, 'session_energy':0.0,
    }
    return {**local, 'migration_source':'fresh_internal_defaults_v1',
            'policy_snapshot':policy, 'startup_plans':{}, 'active':False,
            'meter_baseline':0.0, 'session_start':0.0, 'session_energy':0.0}

def build_runtime(options, *, path, token, http=http.client.HTTPConnection, ws=None, history_enabled=False,profile_enabled=False):
    """Create the actual provider/runtime using an injected or Supervisor endpoint.

    Observe-only binds only read entities and retains the fake, unwritable device.
    Commissioning requires the explicit handover option, then the existing runtime
    performs and verifies SAFE before exposing manual arming.
    """
    from transport import _connect
    native, controls, enabled, legacy, ev_reporting, legacy_retired, health_notifications, notify_service, notify_target_kind=parse_options(options)
    all_inputs=tuple(native.values())
    connect=ws or _connect
    read_client=Supervisor({},all_inputs,http=http,ws=connect,token=token,write_enabled=False,history_enabled=history_enabled,
        profile_roles={role:native[role] for role in ('load','ac','ev_power') if role in native} if profile_enabled else None)
    # The established PV shade model obtains its site geometry from HA's
    # built-in home zone. Read this one stable metadata object at startup; it
    # is not a required native binding, dispatch input, or recurring poll.
    # Missing/invalid geometry leaves shading unqualified instead of guessing.
    def read_location():
        try:
            zone_client=Supervisor({},('zone.home',),http=http,ws=connect,token=token,write_enabled=False)
            attrs=zone_client.state('zone.home').get('attributes',{})
            lat,lon=attrs.get('latitude'),attrs.get('longitude')
            if (isinstance(lat,(int,float)) and not isinstance(lat,bool) and isfinite(float(lat)) and
                isinstance(lon,(int,float)) and not isinstance(lon,bool) and isfinite(float(lon)) and
                -90<=float(lat)<=90 and -180<=float(lon)<=180):
                return (float(lat),float(lon))
        except (AttributeError,KeyError,TypeError,ValueError,RuntimeError,OSError):pass
        return None
    location=read_location()
    seed=load_startup_migration(path)
    if seed is not None:
        snap=seed['policy_snapshot']
        policy=Policy(tuple(tuple(x) for x in snap['blocks']),bool(snap['glide']),
                      float(snap['cutoff']),float(snap['negative']),float(snap['spike']))
        plans=dict(seed['startup_plans'])
        learned=seed
    else:
        if legacy:
            # An explicitly supplied legacy map is an all-or-nothing snapshot.
            # It is consulted only on first start; restart uses the app-owned
            # receipt above and never reads the former helpers again.
            migration_client=Supervisor({},tuple(legacy.values()),http=http,ws=connect,token=token,write_enabled=False)
            states={entity:migration_client.state(entity) for entity in legacy.values()}
            policy,plans=migrate_policy(states,legacy)
            learned=import_local(states,legacy,now=time.time())
            learned['session_start']=(local_timestamp(states[legacy['session_start']]['state'])
                                      if learned['active'] else 0.)
            learned['session_energy']=float(states[legacy['session_energy']]['state'])
            if learned['session_energy']<0: raise ValueError('legacy session energy')
            seed={k:v for k,v in learned.items() if k not in {'meter_baseline','session_start','session_energy'}}
            seed.update({'migration_source':'optional_legacy_snapshot_v1','active':learned['active'],
                         'meter_baseline':learned['meter_baseline'],
                         'session_start':learned['session_start'],
                         'session_energy':learned['session_energy'],
                         'policy_snapshot':{'blocks':policy.blocks,'glide':policy.glide,
                             'cutoff':policy.cutoff,'negative':policy.negative,'spike':policy.spike},
                         'startup_plans':plans})
        else:
            # A clean installation has no dependency on retired HA helpers.
            # The seed is committed by Local's existing atomic startup receipt.
            seed=fresh_start_seed()
            snap=seed['policy_snapshot']
            policy=Policy(tuple(tuple(x) for x in snap['blocks']),snap['glide'],
                          snap['cutoff'],snap['negative'],snap['spike'])
            plans={}
            learned=seed
    control_client=Supervisor(controls,all_inputs,http=http,ws=connect,token=token,write_enabled=enabled) if enabled else None
    t=time.time()
    # Production never falls back to example_inputs. Before live telemetry is
    # observed, the forecast is deliberately invalid and cannot authorize trade.
    inputs=ForecastInputs(t,0.,0.,(),tuple(learned['profile_kw']),0.,
                          load_profile_complete_days=0)
    if location is not None:
        inputs=__import__('dataclasses').replace(inputs,latitude_deg=location[0],longitude_deg=location[1])
    inputs=__import__('dataclasses').replace(inputs,**plans)
    demo_states={eid(k):{} for k in set(__import__('runtime').ROLES+__import__('runtime').READ+__import__('runtime').EXTRA)}
    peer=Peer(t,demo_states)
    peer=Ingest(t,native,read_client)
    app=__import__('runtime').Runtime(peer,policy,inputs,seed,path,
        device=control_client.gateway if control_client else None,
        dispatch=dispatch_settings() if enabled else None,
        preview_dispatch=dispatch_settings())
    app.control_enabled=enabled
    if profile_enabled:app.profile_worker=AuthoritativeProfile(read_client.profile_hourly_statistics)
    app.d['site_geometry_source']='zone.home' if location is not None else 'unavailable'
    # A cold start during a Core outage may miss zone.home. Recheck only
    # on fresh connection, off the control path, if geometry was absent.
    if history_enabled:app.site_geometry_reader=read_location
    # The authenticated Supervisor client owns the constrained MQTT and notify
    # service methods; the runtime's HA gateway remains command-only.
    app.device=control_client if control_client else None
    app.ev_reporting_enabled=bool(enabled and ev_reporting)
    app.notifier=(Notifier(app.j.db,app.device,notify_service,True,kinds={'start','stop'},target_kind=notify_target_kind)
        if enabled and legacy_retired and notify_service else None)
    app.health_notifier=(Notifier(app.j.db,app.device,notify_service,True,
        kinds={'beyond_plan','health_warning','health_reminder','health_recovery'},target_kind=notify_target_kind)
        if enabled and health_notifications and notify_service else None)
    reminder_seconds=options.get('health_fault_reminder_minutes',30)*60
    app.health_warnings=HealthWarnings(app.j.db,app.health_notifier,reminder_seconds=reminder_seconds)
    # Independent warning path: only a configured notify service, with no
    # shared SQLite connection or control authority. During a confirmed input
    # fault one bounded read of a configured input qualifies Core availability.
    report=(lambda title,message:control_client.notify(notify_service,title,message,target_kind=notify_target_kind)) if app.health_notifier else None
    probe=(lambda:read_client.state(native['api'])) if report else None
    receipt=None if path==':memory:' or report is None else os.fspath(path)+'.input-health'
    app.input_watchdog=InputHealthWatchdog(app,report,probe,receipt,reminder_seconds=reminder_seconds)
    profile_seed=options.get('profile_seed','{}')
    if profile_seed.strip() not in ('','{}'):
        # The Local method changes only profile fields and its one-time receipt;
        # imported preferences/session state and all authority remain untouched.
        try:
            with app.guard:app.local.apply_profile_seed(profile_seed)
        except BaseException:
            app.stop()
            raise
    app.dashboard_name='TYN Power Controller · '+('commissioning' if enabled else 'observe-only')
    return app

def _load_options(path='/data/options.json'):
    with open(path,encoding='utf-8') as f: return json.load(f)

class _OperationalLogHandler(logging.handlers.QueueHandler):
    """Bounded diagnostic stdout: never make a controller wait on log I/O."""
    def __init__(self,stream,*,capacity=1024):
        super().__init__(queue.Queue(maxsize=capacity))
        class UTCFormatter(logging.Formatter):
            converter=time.gmtime
        self.output_formatter=UTCFormatter('%(asctime)sZ %(levelname)s %(name)s %(message)s',
                                            datefmt='%Y-%m-%dT%H:%M:%S')
        self.stream=stream
        self._stdout_fd=None
        if stream is sys.stdout:
            try:self._stdout_fd=stream.fileno()
            except (AttributeError,OSError,ValueError):pass
        self.dropped_count=0
        self._reported_drops=0
        self._sink_failures=0
        self._stop_event=threading.Event()
        self._tyn_operational=True
        self.worker=threading.Thread(target=self._drain,name='tyn-operational-log',daemon=True)
        self.worker.start()

    def handleError(self,record):
        # QueueHandler enqueues without blocking. Count a full queue or failed
        # preparation rather than emitting to stderr on the controller thread.
        self.dropped_count+=1

    def _write(self,record):
        # Deliberately not another logging Handler: an unresponsive stdout
        # must not hold a handler lock during interpreter logging shutdown.
        message=self.output_formatter.format(record)+'\n'
        if self._stdout_fd is not None:
            # Avoid acquiring sys.stdout's buffered I/O lock in a daemon that
            # may be blocked during interpreter finalization. The kernel write
            # can block only this diagnostic thread, not controller shutdown.
            pending=memoryview(message.encode('utf-8','backslashreplace'))
            while pending:
                count=os.write(self._stdout_fd,pending)
                if count<=0:raise OSError('stdout unavailable')
                pending=pending[count:]
        else:
            self.stream.write(message);self.stream.flush()

    def _drain(self):
        while not self._stop_event.is_set() or not self.queue.empty():
            try:record=self.queue.get(timeout=.05)
            except queue.Empty:continue
            try:
                dropped=self.dropped_count+self._sink_failures
                if dropped!=self._reported_drops:
                    warning=logging.LogRecord('tyn.logging',logging.WARNING,'',0,
                        'operational_log_backpressure dropped_since_last=%d dropped_total=%d',
                        (dropped-self._reported_drops,dropped),None)
                    self._write(warning)
                    self._reported_drops=dropped
                self._write(record)
            except Exception:
                # Output failure is not a runtime or physical safety failure.
                # The producer and the independent watchdog remain unaffected.
                self._sink_failures+=1
            finally:self.queue.task_done()

    def stop(self,timeout=.5):
        # Normal shutdown drains the queue. An unresponsive output sink does
        # not stall app shutdown or the safety path; the daemon can terminate.
        self._stop_event.set()
        self.worker.join(timeout=timeout)
        return not self.worker.is_alive()


def main():
    # Supervisor collects container stdout. The bounded queue keeps this
    # diagnostic I/O independent of the runtime/heartbeat deadlines.
    root=logging.getLogger()
    root.setLevel(logging.INFO)
    handler=None
    if not any(getattr(h,'_tyn_operational',False) for h in root.handlers):
        handler=_OperationalLogHandler(sys.stdout)
        root.addHandler(handler)
    try:_run_app()
    finally:
        if handler is not None:
            root.removeHandler(handler)
            handler.stop()
            handler.close()


def _run_app():
    options=_load_options()
    token=os.environ.get('SUPERVISOR_TOKEN')
    if not token: raise RuntimeError('Supervisor did not inject SUPERVISOR_TOKEN')
    data=Path('/data'); data.mkdir(parents=True,exist_ok=True)
    app=build_runtime(options,path=str(data/'tyn.sqlite3'),token=token,history_enabled=True,profile_enabled=True)
    server=make_server(app,'0.0.0.0',8099)
    stopped=threading.Event()
    for sig in (signal.SIGINT,signal.SIGTERM): signal.signal(sig,lambda *_:stopped.set())
    event_thread=threading.Thread(target=lambda: _events(app,stopped),name='tyn-ha-events',daemon=True)
    event_thread.start()
    health_thread=threading.Thread(target=lambda:app.input_watchdog.run(stopped),name='tyn-input-health',daemon=True)
    health_thread.start()
    profile_thread=threading.Thread(target=lambda:app.profile_worker.run(stopped),name='tyn-recorder-profile',daemon=True)
    profile_thread.start()
    web_thread=threading.Thread(target=server.serve_forever,name='tyn-dashboard',daemon=True)
    web_thread.start()
    try:logging.getLogger('tyn.app').info('TYN Power Controller started: %s',app.dashboard_name)
    except Exception:pass
    try: stopped.wait()
    finally:
        stopped.set();profile_thread.join(timeout=1)
        server.shutdown(); web_thread.join(timeout=5); server.server_close()
        stopped.set()
        event_thread.join(timeout=25)
        health_thread.join(timeout=5)
        app.stop()

def _events(app,stopped=None,clock=time.time,monotonic=time.monotonic,backoff=(1.,2.,4.,8.,15.,30.,60.)):
    """One stream owner, bounded and interruptible retry for transport loss."""
    log=logging.getLogger('tyn.input_stream')
    stopped=stopped if stopped is not None else threading.Event()
    if not backoff or any(x<0 for x in backoff):raise ValueError('input backoff')
    attempt=0
    while not stopped.is_set() and not app.closed:
        began=monotonic()
        try:
            app.peer.run(app,clock,stop_event=stopped)
            if stopped.is_set() or app.closed:return
            raise CoreUnavailable('subscription ended')
        except (CoreUnavailable,ConnectionError,TimeoutError,EOFError) as exc:
            if stopped.is_set() or app.closed:return
            if monotonic()-began>=60.:attempt=0
            delay=backoff[min(attempt,len(backoff)-1)];attempt+=1
            app.errors['input_stream']='disconnected; retrying fresh subscription'
            log.warning('input_stream_retry exception_type=%s delay_seconds=%s',type(exc).__name__,delay)
            stopped.wait(delay)
        except Exception as exc:
            # Fail closed on an unknown invariant/programming error. Do not
            # start a second stream or bury it under retry spam; watchdog and
            # independent safety continue to report the stalled runtime.
            app.errors['input_stream']='fatal subscription failure: '+type(exc).__name__
            log.error('input_stream_fatal exception_type=%s',type(exc).__name__)
            return

