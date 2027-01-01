"""Deduplicated EV event delivery through one configured HA notify service."""
import hashlib,json,sqlite3,logging,os,tempfile,time
from math import isfinite

class Notifier:
    """At-most-once delivery: persist an attempt before calling HA.

    A process/transport failure after HA accepted a request cannot be made
    exactly-once over the Core API. Such attempts are recorded as uncertain and
    are never replayed automatically, avoiding duplicate start/stop alerts.
    """
    def __init__(self,db,device,service,enabled,kinds=None,target_kind='entity'):
        self.db,self.device,self.service,self.enabled=db,device,service,bool(enabled)
        self.target_kind=target_kind
        self.kinds=set(kinds) if kinds is not None else {'start','stop','beyond_plan','health_warning','health_reminder','health_recovery'}
        db.execute('CREATE TABLE IF NOT EXISTS notification_delivery(event_id TEXT PRIMARY KEY,status TEXT NOT NULL,at REAL NOT NULL)')
        db.commit()
    def deliver(self,events,now):
        if not self.enabled:return []
        if self.device is None or not self.service:raise RuntimeError('notification adapter unavailable')
        delivered=[]
        for event in events:
            kind=event.get('kind')
            if kind not in self.kinds:continue
            canonical=json.dumps({k:event.get(k) for k in ('kind','at','start','kwh','elapsed','category')},
                                 sort_keys=True,separators=(',',':'),allow_nan=False)
            event_id=hashlib.sha256(canonical.encode()).hexdigest()
            self.db.execute('BEGIN IMMEDIATE')
            try:
                exists=self.db.execute('SELECT 1 FROM notification_delivery WHERE event_id=?',(event_id,)).fetchone()
                if exists:self.db.commit();continue
                self.db.execute('INSERT INTO notification_delivery VALUES(?,?,?)',(event_id,'attempted',now))
                self.db.commit()
            except BaseException:
                self.db.rollback();raise
            if kind=='start':title='EV charging started'; message='Actual EV charging was detected.'
            elif kind=='stop':
                title='EV charging stopped'
                if event.get('kwh') is None:message='Session energy unavailable.'
                elif event.get('complete',True):message=f"Actual session: {float(event['kwh']):.2f} kWh."
                else:message=f"Partial session energy: {float(event['kwh']):.2f} kWh; meter continuity was interrupted."
            elif kind=='beyond_plan':title='EV plan exceeded'; message='Actual EV charging continued beyond the planned end.'
            elif kind=='health_warning':
                title='TYN controller warning'
                message='Controller health needs attention: '+str(event.get('category','unknown'))+'.'
            elif kind=='health_reminder':
                title='TYN controller warning persists'
                message='Controller health still needs attention: '+str(event.get('category','unknown'))+'.'
            else:
                title='TYN controller recovered'
                message='Controller health recovered: '+str(event.get('category','unknown'))+'.'
            try:
                self.device.notify(self.service,title,message,target_kind=self.target_kind)
                self.db.execute('UPDATE notification_delivery SET status=? WHERE event_id=?',('sent',event_id))
                self.db.commit();delivered.append(event_id)
            except Exception:
                try:
                    self.db.execute('UPDATE notification_delivery SET status=? WHERE event_id=?',('uncertain',event_id));self.db.commit()
                except sqlite3.Error:pass
        return delivered


class HealthWarnings:
    """Persist deduplicated health transitions using the existing notifier."""
    def __init__(self,db,notifier=None,reminder_seconds=1800.):
        self.db,self.notifier=db,notifier
        self.reminder_seconds=float(reminder_seconds)
        if not 1800<=self.reminder_seconds<=86400:raise ValueError('health reminder interval')
        db.execute('CREATE TABLE IF NOT EXISTS health_warning_state(category TEXT PRIMARY KEY,active INTEGER NOT NULL,since REAL NOT NULL)')
        # Keep the original three-column state table unchanged: previous
        # releases use positional INSERTs, including during app rollback.
        # One cursor per active episode is sufficient; no warning history.
        db.execute('CREATE TABLE IF NOT EXISTS health_warning_reminder(category TEXT PRIMARY KEY,since REAL NOT NULL,last_warning_at REAL NOT NULL)')
        db.execute('CREATE TABLE IF NOT EXISTS health_vova_cursor(singleton INTEGER PRIMARY KEY CHECK(singleton=1),slot REAL NOT NULL,completed_at REAL NOT NULL)')
        db.commit()
    def mark_vova_complete(self,slot,completed_at):
        row=self.db.execute('SELECT slot FROM health_vova_cursor WHERE singleton=1').fetchone()
        if row and float(slot)<=float(row[0]):return False
        self.db.execute('INSERT OR REPLACE INTO health_vova_cursor VALUES(1,?,?)',(float(slot),float(completed_at)))
        self.db.commit();return True
    def last_vova_complete(self):
        row=self.db.execute('SELECT slot,completed_at FROM health_vova_cursor WHERE singleton=1').fetchone()
        return None if row is None else (float(row[0]),float(row[1]))
    def update(self,conditions,now,delays=None):
        events=[]
        delays=delays or {}
        for category,active in sorted(conditions.items()):
            row=self.db.execute('SELECT s.active,s.since,r.since,r.last_warning_at FROM health_warning_state s LEFT JOIN health_warning_reminder r ON r.category=s.category WHERE s.category=?',(category,)).fetchone()
            prior=int(row[0]) if row else 0
            has_cursor=bool(row and row[2] is not None)
            if active and prior!=1:
                if prior!=-1:
                    since=float(now)
                    if float(delays.get(category,0.))>0:
                        self.db.execute('INSERT OR REPLACE INTO health_warning_state(category,active,since) VALUES(?,?,?)',(category,-1,since))
                        if has_cursor:self.db.execute('DELETE FROM health_warning_reminder WHERE category=?',(category,))
                        continue
                else:since=float(row[1])
                if now-since>=float(delays.get(category,0.)):
                    self.db.execute('INSERT OR REPLACE INTO health_warning_state(category,active,since) VALUES(?,?,?)',(category,1,since))
                    self.db.execute('INSERT OR REPLACE INTO health_warning_reminder VALUES(?,?,?)',(category,since,float(now)))
                    events.append({'kind':'health_warning','category':category,'at':float(now)})
                elif not row:
                    self.db.execute('INSERT INTO health_warning_state(category,active,since) VALUES(?,?,?)',(category,-1,since))
            elif active and prior==1:
                # An intervening older release may have replaced the state
                # with a new episode. Its current `since` wins over a stale
                # reminder cursor retained from that previous episode.
                last=float(row[3]) if has_cursor and row[2]==row[1] else float(row[1])
                if now-last>=self.reminder_seconds:
                    self.db.execute('INSERT OR REPLACE INTO health_warning_reminder VALUES(?,?,?)',(category,float(row[1]),float(now)))
                    events.append({'kind':'health_reminder','category':category,'at':float(now)})
            elif prior==1 and not active:
                self.db.execute('INSERT OR REPLACE INTO health_warning_state(category,active,since) VALUES(?,?,?)',(category,0,float(now)))
                if has_cursor:self.db.execute('DELETE FROM health_warning_reminder WHERE category=?',(category,))
                events.append({'kind':'health_recovery','category':category,'at':float(now)})
            elif not active and row and prior!=0:
                self.db.execute('UPDATE health_warning_state SET active=0,since=? WHERE category=?',(float(now),category))
                if has_cursor:self.db.execute('DELETE FROM health_warning_reminder WHERE category=?',(category,))
            elif not active and has_cursor:
                # Reconcile an older release's already-cleared warning once.
                self.db.execute('DELETE FROM health_warning_reminder WHERE category=?',(category,))
            elif not row:
                self.db.execute('INSERT OR IGNORE INTO health_warning_state(category,active,since) VALUES(?,?,?)',(category,0,float(now)))
        self.db.commit()
        if self.notifier is not None and events:self.notifier.deliver(events,now)
        return tuple(events)


class InputHealthWatchdog:
    """Single independent reporter, never a device writer or runtime DB user.

    An episode is confirmed after a minute without a committed input pass.
    The tiny optional receipt survives process restart; no telemetry or history
    is stored. A failed connectivity probe never calls the notify service.
    """
    def __init__(self,app,notify=None,probe=None,receipt=None,reminder_seconds=1800.,
                 delay=60.,retry=60.,monotonic=time.monotonic,clock=time.time):
        self.app,self.notify,self.probe,self.receipt=app,notify,probe,receipt
        self.reminder=float(reminder_seconds);self.delay=float(delay);self.retry=float(retry)
        if not 1800<=self.reminder<=86400 or self.delay<=0 or self.retry<=0:raise ValueError('input watchdog timing')
        self.monotonic,self.clock=monotonic,clock
        self.log=logging.getLogger('tyn.input_watchdog')
        self.episode=None;self.probe_after=0.;self._read_receipt()

    def _read_receipt(self):
        if not self.receipt:return
        try:
            with open(self.receipt,encoding='utf-8') as file:row=json.load(file)
            if (set(row)!={'since','last_attempt','phase'} or row['phase'] not in ('fault','recovery') or
                    not all(type(row[k]) in (int,float) and isfinite(row[k]) and row[k]>=0 for k in ('since','last_attempt'))):
                raise ValueError('input warning receipt')
            self.episode=row
        except FileNotFoundError:pass
        except (OSError,ValueError,TypeError):self.log.warning('input_fault_receipt_unavailable')

    def _save(self):
        if not self.receipt:return
        path=os.fspath(self.receipt);tmp=None
        try:
            if self.episode is None:
                try:os.unlink(path)
                except FileNotFoundError:pass
            else:
                fd,tmp=tempfile.mkstemp(prefix='.input-health-',dir=os.path.dirname(os.path.abspath(path)))
                with os.fdopen(fd,'w',encoding='utf-8') as file:
                    json.dump(self.episode,file,allow_nan=False);file.flush();os.fsync(file.fileno())
                os.replace(tmp,path)
            directory=os.open(os.path.dirname(os.path.abspath(path)),os.O_RDONLY)
            try:os.fsync(directory)
            finally:os.close(directory)
        except OSError:self.log.warning('input_fault_receipt_unavailable')
        finally:
            if tmp is not None:
                try:os.unlink(tmp)
                except FileNotFoundError:pass

    def check(self):
        now=self.monotonic();wall=self.clock()
        age=max(0.,now-self.app.ctrl.last_runtime_progress_mono)
        healthy=bool(self.app.online and self.app.input_session_ready and age<self.delay)
        if healthy:
            if self.episode is None:return
            if self.episode['phase']!='recovery':
                self.episode.update(phase='recovery',last_attempt=0.)
                self.probe_after=0.
                self.log.info('input_stream_recovered')
                self._save()
        else:
            if self.episode is None:
                if age<self.delay:return
                self.episode={'since':max(0.,wall-age),'last_attempt':0.,'phase':'fault'}
                self.log.warning('input_stream_fault confirmed_no_progress_seconds=%d',int(age))
                self._save()
            elif self.episode['phase']=='recovery':
                # Recovery was not delivered before another interruption;
                # coalesce it into the still-unresolved episode.
                # A brief start/reconnect is not yet a confirmed new fault.
                if age<self.delay:return
                self.episode['phase']='fault';self._save()
        if self.notify is None:
            if healthy:self.episode=None;self._save()
            return
        if now<self.probe_after:return
        last=self.episode['last_attempt']
        # Persist before external delivery. An uncertain response cannot cause
        # a burst after restart. A recovered episode is delivered once the
        # service is reachable, even if no earlier warning reached the user.
        if last and 0<=wall-last<self.reminder:return
        if self.probe is not None:
            try:self.probe()
            except Exception:
                self.probe_after=now+self.retry
                return
        phase=self.episode['phase']
        elapsed=max(0,int((wall-self.episode['since'])//60))
        if phase=='recovery':
            title='TYN input stream recovered'
            message=f'Native input processing resumed after a fault lasting approximately {elapsed} minutes. This confirms the input stream, not plant readiness or dispatch authority.'
        else:
            title='TYN input stream warning' if not last else 'TYN input stream warning persists'
            message='No committed native input processing for approximately '+str(elapsed)+' minutes. Check the controller and HA connection.'
        self.episode['last_attempt']=wall;self._save()
        try:self.notify(title,message)
        except Exception:
            self.log.warning('input_fault_notification_delivery_uncertain')
            return
        if phase=='recovery':self.episode=None;self._save()

    def run(self,stopped):
        while not stopped.is_set():
            try:self.check()
            except Exception as exc:
                self.log.error('input_health_monitor_error exception_type=%s',type(exc).__name__)
            stopped.wait(5.)
