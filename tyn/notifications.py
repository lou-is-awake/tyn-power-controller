"""Deduplicated EV event delivery through one configured HA notify service."""
import hashlib,json,sqlite3

class Notifier:
    """At-most-once delivery: persist an attempt before calling HA.

    A process/transport failure after HA accepted a request cannot be made
    exactly-once over the Core API. Such attempts are recorded as uncertain and
    are never replayed automatically, avoiding duplicate start/stop alerts.
    """
    def __init__(self,db,device,service,enabled):
        self.db,self.device,self.service,self.enabled=db,device,service,bool(enabled)
        db.execute('CREATE TABLE IF NOT EXISTS notification_delivery(event_id TEXT PRIMARY KEY,status TEXT NOT NULL,at REAL NOT NULL)')
        db.commit()
    def deliver(self,events,now):
        if not self.enabled:return []
        if self.device is None or not self.service:raise RuntimeError('notification adapter unavailable')
        delivered=[]
        for event in events:
            kind=event.get('kind')
            if kind not in {'start','stop','beyond_plan'}:continue
            canonical=json.dumps({k:event.get(k) for k in ('kind','at','start','kwh','elapsed')},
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
                message='Actual session: '+(f"{float(event['kwh']):.2f} kWh." if event.get('kwh') is not None else 'energy unavailable.')
            else:title='EV plan exceeded'; message='Actual EV charging continued beyond the planned end.'
            try:
                self.device.notify(self.service,title,message)
                self.db.execute('UPDATE notification_delivery SET status=? WHERE event_id=?',('sent',event_id))
                self.db.commit();delivered.append(event_id)
            except Exception:
                try:
                    self.db.execute('UPDATE notification_delivery SET status=? WHERE event_id=?',('uncertain',event_id));self.db.commit()
                except sqlite3.Error:pass
        return delivered
