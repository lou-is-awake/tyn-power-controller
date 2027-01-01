"""Deduplicated EV event delivery through one configured HA notify service."""
import hashlib,json,sqlite3

class Notifier:
    """At-most-once delivery: persist an attempt before calling HA.

    A process/transport failure after HA accepted a request cannot be made
    exactly-once over the Core API. Such attempts are recorded as uncertain and
    are never replayed automatically, avoiding duplicate start/stop alerts.
    """
    def __init__(self,db,device,service,enabled,kinds=None,target_kind='entity'):
        self.db,self.device,self.service,self.enabled=db,device,service,bool(enabled)
        self.target_kind=target_kind
        self.kinds=set(kinds) if kinds is not None else {'start','stop','beyond_plan','health_warning','health_recovery'}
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
    def __init__(self,db,notifier=None):
        self.db,self.notifier=db,notifier
        db.execute('CREATE TABLE IF NOT EXISTS health_warning_state(category TEXT PRIMARY KEY,active INTEGER NOT NULL,since REAL NOT NULL)')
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
            row=self.db.execute('SELECT active,since FROM health_warning_state WHERE category=?',(category,)).fetchone()
            prior=int(row[0]) if row else 0
            if active and prior!=1:
                if prior!=-1:
                    since=float(now)
                    if float(delays.get(category,0.))>0:
                        self.db.execute('INSERT OR REPLACE INTO health_warning_state VALUES(?,?,?)',(category,-1,since))
                        continue
                else:since=float(row[1])
                if now-since>=float(delays.get(category,0.)):
                    self.db.execute('INSERT OR REPLACE INTO health_warning_state VALUES(?,?,?)',(category,1,since))
                    events.append({'kind':'health_warning','category':category,'at':float(now)})
                elif not row:
                    self.db.execute('INSERT INTO health_warning_state VALUES(?,?,?)',(category,-1,since))
            elif prior==1 and not active:
                self.db.execute('INSERT OR REPLACE INTO health_warning_state VALUES(?,?,?)',(category,0,float(now)))
                events.append({'kind':'health_recovery','category':category,'at':float(now)})
            elif not active and row and prior!=0:
                self.db.execute('UPDATE health_warning_state SET active=0,since=? WHERE category=?',(float(now),category))
            elif not row:
                self.db.execute('INSERT OR IGNORE INTO health_warning_state VALUES(?,?,?)',(category,0,float(now)))
        self.db.commit()
        if self.notifier is not None and events:self.notifier.deliver(events,now)
        return tuple(events)
