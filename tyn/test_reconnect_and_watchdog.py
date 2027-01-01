"""Offline Core restart and independently delivered persistent warning regressions."""
import sqlite3,tempfile,threading,unittest
from types import SimpleNamespace
from pathlib import Path
from native import fixture,synthetic_dispatch_settings
from runtime import stamp,iso
from ha_app import _events
from notifications import InputHealthWatchdog,HealthWarnings,Notifier
from transport import StateUnavailable,CoreUnavailable
from test_native_qualification import install_initial_states
from test_ha_app import FakeWS,fixture_options,parse_options
from websockets.exceptions import ConnectionClosedOK
from websockets.frames import Close

T=int(stamp('2026-12-04T12:00:00+11:00'))

class Session(FakeWS):
    def __init__(self,after_ready):super().__init__();self.after_ready=after_ready
    def recv(self,timeout):
        if self.queue:return super().recv(timeout)
        self.after_ready()
        raise ConnectionClosedOK(Close(1000,''),Close(1000,''),True)

class ReconnectTests(unittest.TestCase):
    def scenario(self,disarm=False):
        endpoint,app=fixture(T,dispatch=synthetic_dispatch_settings(),synthetic_history=True)
        self.addCleanup(app.stop)
        app.safety_heartbeat.stop()
        stopped=threading.Event();attempts=[];checked=[];clock=[T]
        app.peer.core._ws=lambda: factory()
        def first():
            self.assertTrue(app.online);self.assertTrue(app.input_session_ready)
            app.ctrl.arm()
            if disarm:app.ctrl.release()
            self.assertEqual(app.j.arm_requested(),not disarm)
            checked.append(len(app.ctrl.dev.log))
        def recovered():
            self.assertTrue(app.online);self.assertTrue(app.input_session_ready)
            self.assertEqual(app.arm_requested,not disarm)
            self.assertEqual(app.j.arm_requested(),not disarm)
            self.assertNotIn('input_stream',app.errors)
            self.assertTrue(app.stream.locked())
            self.assertEqual(app.peer.listeners,1)
            self.assertEqual(app.j.db.execute('SELECT count(*) FROM telemetry WHERE t=?',(T+15,)).fetchone()[0],1)
            if disarm:
                self.assertEqual(len(app.ctrl.dev.log),checked[0]);self.assertFalse(app.ctrl.armed)
                self.assertTrue(app.ctrl.released)
            else:
                self.assertTrue(app.ctrl.armed)
                self.assertGreaterEqual(len(app.ctrl.dev.log),checked[0])
            stopped.set();checked.append('recovered')
        def factory():
            attempts.append(1)
            if len(attempts)==1:return Session(first)
            self.assertFalse(app.online);self.assertFalse(app.input_session_ready)
            self.assertEqual(app.peer.listeners,0)
            if len(attempts)==2:raise ConnectionRefusedError('synthetic Core down')
            clock[0]=T+15
            for state in endpoint.states.values():
                if isinstance(state,dict):
                    state['last_updated']=iso(clock[0]);state['last_reported']=iso(clock[0])
            return Session(recovered)
        _events(app,stopped,clock=lambda:clock[0],backoff=(0.,))
        self.assertEqual(len(attempts),3)
        self.assertEqual(checked[-1],'recovered')
        self.assertFalse(app.stream.locked());self.assertFalse(app.online)
        self.assertEqual(app.peer.listeners,0)
        self.assertEqual(app.j.arm_requested(),not disarm)
        self.assertEqual(app.j.db.execute('SELECT home,ac,pv,soc,ev FROM telemetry WHERE t=?',(T,)).fetchone(),(None,None,None,None,None))

    def test_websocket_close_and_retry_restores_retained_arm(self):self.scenario()
    def test_disarm_reconnect_never_writes(self):self.scenario(disarm=True)

    def test_fatal_invariant_does_not_retry_or_start_second_stream(self):
        _,app=fixture(T)
        self.addCleanup(app.stop)
        app.stream.acquire()
        try:
            _events(app,threading.Event(),backoff=(0.,))
            self.assertIn('fatal subscription failure',app.errors['input_stream'])
            self.assertTrue(app.stream.locked())
        finally:app.stream.release()

    def test_stop_interrupts_backoff(self):
        _,app=fixture(T);self.addCleanup(app.stop)
        stopped=threading.Event();entered=threading.Event();attempts=[]
        def failure():attempts.append(1);entered.set();raise ConnectionRefusedError('Core down')
        app.peer.core._ws=failure
        thread=threading.Thread(target=lambda:_events(app,stopped,backoff=(60.,)))
        thread.start();self.assertTrue(entered.wait(1));stopped.set();thread.join(2)
        self.assertFalse(thread.is_alive());self.assertEqual(len(attempts),1)
        self.assertFalse(app.stream.locked())

    def test_missing_entity_after_core_restart_is_unavailable_not_fatal(self):
        endpoint,app=fixture(T);self.addCleanup(app.stop)
        stop=threading.Event();calls=[];original=app.peer.core.state
        def state(entity):
            if entity==app.peer.ids['soc']:raise StateUnavailable('not registered yet')
            return original(entity)
        app.peer.core.state=state
        def connected():
            self.assertTrue(app.online)
            self.assertFalse(app.source.observe().ready)
            self.assertEqual(app.source.telemetry_status()['soc']['status'],'unavailable')
            calls.append(1);stop.set()
        app.peer.core._ws=lambda:Session(connected)
        _events(app,stop,clock=lambda:T,backoff=(0.,))
        self.assertEqual(calls,[1]);self.assertFalse(app.stream.locked())

    def test_repeated_connection_failure_backoff_is_bounded(self):
        _,app=fixture(T);self.addCleanup(app.stop)
        waits=[]
        class Stop:
            def is_set(self):return len(waits)>=8
            def wait(self,delay):waits.append(delay);return self.is_set()
        def failure():raise CoreUnavailable('Core down')
        app.peer.core._ws=failure
        _events(app,Stop(),monotonic=lambda:0.)
        self.assertEqual(waits,[1.,2.,4.,8.,15.,30.,60.,60.]);self.assertFalse(app.stream.locked())

    def test_existing_options_default_to_30_minutes_without_changes(self):
        options,_,_=fixture_options(control=True)
        self.assertNotIn('health_fault_reminder_minutes',options)
        self.assertTrue(parse_options(options)[2])
        options['health_fault_reminder_minutes']=15
        with self.assertRaises(ValueError):parse_options(options)
        options['health_fault_reminder_minutes']=60
        self.assertTrue(parse_options(options)[2])

class WarningTests(unittest.TestCase):
    def setup_watchdog(self,receipt=None):
        tm=[0.];app=SimpleNamespace(online=False,input_session_ready=False,ctrl=SimpleNamespace(last_runtime_progress_mono=0.))
        sent=[];available=[True];probes=[]
        def probe():
            probes.append(tm[0])
            if not available[0]:raise ConnectionError
        watch=InputHealthWatchdog(app,lambda title,msg:sent.append((title,msg)),probe,receipt,
                                  monotonic=lambda:tm[0],clock=lambda:10000+tm[0])
        return watch,tm,app,sent,available,probes

    def test_stalled_online_and_persistent_warning_rate(self):
        watch,tm,app,sent,_,_=self.setup_watchdog()
        app.online=True;app.input_session_ready=True
        tm[0]=59;watch.check();self.assertEqual(sent,[])
        tm[0]=60;watch.check();self.assertEqual(len(sent),1)
        tm[0]=1799;watch.check();self.assertEqual(len(sent),1)
        tm[0]=1860;watch.check();self.assertEqual(len(sent),2)
        self.assertIn('persists',sent[-1][0])
        tm[0]=1861;app.ctrl.last_runtime_progress_mono=1861;app.input_session_ready=False
        watch.check();self.assertEqual(len(sent),2)
        app.input_session_ready=True;watch.check();watch.check()
        self.assertEqual(len(sent),3);self.assertIn('recovered',sent[-1][0])
        self.assertIn('input processing resumed',sent[-1][1]);self.assertIn('not plant readiness',sent[-1][1])

    def test_core_outage_defers_warning_until_probe_returns(self):
        with tempfile.TemporaryDirectory() as tmp:
            receipt=Path(tmp)/'warning.json'
            watch,tm,app,sent,available,probes=self.setup_watchdog(receipt)
            available[0]=False;tm[0]=60;watch.check();self.assertTrue(receipt.exists());self.assertEqual(sent,[])
            tm[0]=61;watch.check();self.assertEqual(probes,[60])
            # During restart the outstanding episode remains durable; new
            # committed processing and REST success permit one recovery alert.
            resumed=InputHealthWatchdog(app,lambda title,msg:sent.append((title,msg)),lambda:None,receipt,
                                        monotonic=lambda:tm[0],clock=lambda:10000+tm[0])
            tm[0]=65;app.online=True;app.input_session_ready=True;app.ctrl.last_runtime_progress_mono=65
            resumed.check();resumed.check();self.assertEqual(len(sent),1);self.assertIn('recovered',sent[0][0])
            self.assertFalse(receipt.exists())

    def test_health_reminders_durable_and_one_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'state.sqlite';db=sqlite3.connect(path);monitor=HealthWarnings(db)
            self.assertEqual(monitor.update({'failure':True},100)[0]['kind'],'health_warning')
            self.assertEqual(monitor.update({'failure':True},1899),())
            db.close();db=sqlite3.connect(path);monitor=HealthWarnings(db)
            self.assertEqual(monitor.update({'failure':True},1900)[0]['kind'],'health_reminder')
            self.assertEqual(monitor.update({'failure':True},1901),())
            self.assertEqual(monitor.update({'failure':False},1902)[0]['kind'],'health_recovery')
            self.assertEqual(monitor.update({'failure':False},1903),());db.close()

    def test_old_warning_schema_migrates_without_losing_active_episode(self):
        db=sqlite3.connect(':memory:');self.addCleanup(db.close)
        db.execute('CREATE TABLE health_warning_state(category TEXT PRIMARY KEY,active INTEGER NOT NULL,since REAL NOT NULL)')
        db.execute('INSERT INTO health_warning_state VALUES(?,?,?)',('old_warning',1,100.))
        monitor=HealthWarnings(db)
        self.assertEqual(monitor.update({'old_warning':True},1899),())
        self.assertEqual(monitor.update({'old_warning':True},1900)[0]['kind'],'health_reminder')
        self.assertEqual(monitor.update({'old_warning':False},1901)[0]['kind'],'health_recovery')

    def test_rollback_legacy_positional_warning_writes_and_reupgrade(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'state.sqlite';db=sqlite3.connect(path)
            monitor=HealthWarnings(db)
            monitor.update({'failure':True},100)
            self.assertEqual([r[1] for r in db.execute('PRAGMA table_info(health_warning_state)')],['category','active','since'])
            db.close()
            # The exact pre-reminder three-column SQL statements still work
            # when the previous app reopens this same on-disk database.
            db=sqlite3.connect(path)
            db.execute('INSERT OR IGNORE INTO health_warning_state VALUES(?,?,?)',('other',0,101.))
            db.execute('INSERT OR REPLACE INTO health_warning_state VALUES(?,?,?)',('failure',0,200.))
            db.execute('INSERT OR REPLACE INTO health_warning_state VALUES(?,?,?)',('failure',1,201.))
            db.commit();db.close()
            db=sqlite3.connect(path);monitor=HealthWarnings(db)
            # Old episode cursor must not make the replacement episode warn
            # prematurely, even though it was left in the new table on rollback.
            self.assertEqual(monitor.update({'failure':True},1900),())
            self.assertEqual(monitor.update({'failure':True},2001)[0]['kind'],'health_reminder')
            self.assertEqual(monitor.update({'failure':True},2002),())
            db.execute('UPDATE health_warning_state SET active=0,since=? WHERE category=?',(2003.,'failure'))
            db.commit();db.close()
            db=sqlite3.connect(path);monitor=HealthWarnings(db)
            self.assertEqual(monitor.update({'failure':False},2004),())
            self.assertEqual(db.execute('SELECT count(*) FROM health_warning_reminder WHERE category=?',('failure',)).fetchone()[0],0)
            db.close()

    def test_uncertain_recovery_attempt_is_not_replayed_on_brief_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            receipt=Path(tmp)/'warning.json'
            watch,tm,app,sent,_,_=self.setup_watchdog(receipt)
            tm[0]=60;watch.check();self.assertEqual(len(sent),1)
            def uncertain(title,msg):sent.append((title,msg));raise ConnectionError
            watch.notify=uncertain
            tm[0]=61;app.online=True;app.input_session_ready=True;app.ctrl.last_runtime_progress_mono=61
            watch.check();self.assertEqual(len(sent),2);self.assertTrue(receipt.exists())
            resumed=InputHealthWatchdog(app,lambda title,msg:sent.append((title,msg)),lambda:None,receipt,
                                        monotonic=lambda:tm[0],clock=lambda:10000+tm[0])
            tm[0]=62;app.online=False;app.input_session_ready=False;resumed.check()
            tm[0]=63;app.online=True;app.input_session_ready=True;app.ctrl.last_runtime_progress_mono=63
            resumed.check();self.assertEqual(len(sent),2)

    def test_reminder_is_delivered_with_distinct_message(self):
        db=sqlite3.connect(':memory:');self.addCleanup(db.close);sent=[]
        device=SimpleNamespace(notify=lambda *args,**kwargs:sent.append(args))
        monitor=HealthWarnings(db,Notifier(db,device,'notify.example',True))
        monitor.update({'failure':True},100);monitor.update({'failure':True},1900)
        monitor.update({'failure':False},1901);monitor.update({'failure':False},1902)
        self.assertEqual(len(sent),3);self.assertIn('persists',sent[1][1]);self.assertIn('recovered',sent[2][1])

    def test_intentional_manual_pauses_missed_economics_but_real_fault_warns(self):
        endpoint,app=fixture(T,dispatch=synthetic_dispatch_settings(),synthetic_history=True)
        self.addCleanup(app.stop);app.safety_heartbeat.stop();install_initial_states(endpoint,app)
        app.connect();app.ctrl.arm();app.health_warnings=HealthWarnings(app.j.db)
        app.manual_dispatch('self')
        app._update_health_warnings(T+1900)
        self.assertIsNone(app.j.db.execute("SELECT active FROM health_warning_state WHERE category='vo_va_not_completed'").fetchone())
        # A real failed SAFE/readback remains actionable while manual is selected.
        app.ctrl.safety_pending=True
        app._update_health_warnings(T+1930);app._update_health_warnings(T+1960)
        self.assertEqual(app.j.db.execute("SELECT active FROM health_warning_state WHERE category='command_readback_safe_or_release_failure'").fetchone(),(1,))

    def test_long_offline_episode_does_not_duplicate_watchdog_as_economic_warning(self):
        endpoint,app=fixture(T,dispatch=synthetic_dispatch_settings(),synthetic_history=True)
        self.addCleanup(app.stop);app.safety_heartbeat.stop();install_initial_states(endpoint,app)
        app.connect();app.ctrl.arm();app.health_warnings=HealthWarnings(app.j.db)
        app._update_health_warnings(T)
        app.disconnect();app.peer.t=T+901
        # Existing normal warning evaluator is not the input outage notifier.
        app._update_health_warnings(T+901)
        self.assertEqual(app.j.db.execute("SELECT active FROM health_warning_state WHERE category='arm_or_authority_loss'").fetchone(),(0,))
        app.connect()
        self.assertEqual(app.j.db.execute("SELECT active FROM health_warning_state WHERE category='vo_va_not_completed'").fetchone(),(0,))

if __name__=='__main__':unittest.main()
