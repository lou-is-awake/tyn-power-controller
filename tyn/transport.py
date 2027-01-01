"""Allowlisted Home Assistant Supervisor proxy adapter for the HA App."""
import http.client
import json
import os
import re
import time
from datetime import datetime,timedelta,timezone
from math import isfinite
from zoneinfo import ZoneInfo
from urllib.parse import urlencode,quote
from runtime_types import HA, MODES

class CoreUnavailable(ConnectionError,RuntimeError):
    """Retryable Core API transport or service availability failure."""

class StateUnavailable(RuntimeError):
    """An allowlisted entity is not present in Core's current state registry."""

def _connect():
    from websockets.sync.client import connect
    return connect('ws://supervisor/core/websocket',proxy=None,open_timeout=4,close_timeout=2)

def live(bindings, inputs, *, write_enabled=False, token=None, history_enabled=False):
    """Construct an API client. Writes are denied unless the install is in its
    explicit post-handover commissioning phase."""
    return Supervisor(bindings, inputs, http=http.client.HTTPConnection, ws=_connect,
                      token=os.environ.get("SUPERVISOR_TOKEN") if token is None else token,
                      write_enabled=write_enabled,history_enabled=history_enabled)

class Supervisor:
    def __init__(self,bindings,inputs,*,http,ws,token,write_enabled=False,history_enabled=False,profile_roles=None):
        if not token or not re.fullmatch(r'[A-Za-z0-9._~+/=-]+',token):
            raise ValueError('token')
        self._http,self._ws,self._token=http,ws,token
        self.history_enabled=bool(history_enabled)
        self.write_enabled=bool(write_enabled)
        self.inputs=frozenset(inputs)
        if not all(re.fullmatch(r'(zone|weather|sensor|binary_sensor|switch|number|select|input_boolean|input_number|input_text|input_select|input_datetime)\.[a-z0-9_]+',k) for k in self.inputs):
            raise ValueError('input binding')
        self._ids=frozenset(bindings.values()) if bindings else frozenset()
        self.gateway=HA(self._request,bindings,MODES) if bindings else None
        # Optional statistics access is a separate, production-read-client
        # capability: only the required native load/AC and optional EV power bindings, never
        # arbitrary statistic IDs or arbitrary WebSocket commands.
        self._profile_roles=None if profile_roles is None else dict(profile_roles)
        if self._profile_roles is not None:
            if (self.write_enabled or self.gateway is not None or
                    set(self._profile_roles)-{'load','ac','ev_power'} or
                    len(set(self._profile_roles.values()))!=len(self._profile_roles) or
                    not set(self._profile_roles.values())<=self.inputs or
                    any(not entity.startswith('sensor.') for entity in self._profile_roles.values())):
                raise PermissionError('profile statistic binding')
    def _request(self,method,path,data):
        if method=='GET':
            if path not in {'/states/'+k for k in self._ids|self.inputs} or data is not None:
                raise PermissionError('input')
        elif method=='POST' and path=='/services/weather/get_forecasts?return_response':
            eid=data.get('entity_id')
            if eid not in self.inputs or not eid.startswith('weather.') or data!={'entity_id':eid,'type':'hourly'}:
                raise PermissionError('weather')
        elif method=='POST':
            if not self.write_enabled: raise PermissionError('observe-only')
            eid=data.get('entity_id')
            if eid not in self._ids: raise PermissionError('target')
            mode=eid.startswith('select.')
            if path!=('/services/select/select_option' if mode else '/services/number/set_value'):
                raise PermissionError('action')
            if set(data)!={'entity_id','option' if mode else 'value'}: raise PermissionError('fields')
        else: raise PermissionError('method')
        conn=self._http('supervisor',80,timeout=4)
        try:
            conn.request(method,'/core/api'+path,None if data is None else json.dumps(data,allow_nan=False),
                         {'Authorization':'Bearer '+self._token,'Content-Type':'application/json'})
            r=conn.getresponse()
            if r.status in (408,429) or r.status>=500:raise CoreUnavailable('Core unavailable')
            if method=='GET' and r.status==404:raise StateUnavailable('Core input not currently present')
            if r.status!=200: raise RuntimeError('Core unavailable')
            obj=json.loads(r.read(1048576))
            if method=='GET' and '/states/'+obj['entity_id']!=path: raise ValueError('mismatched state')
            return obj
        except (ConnectionError,TimeoutError,http.client.HTTPException) as exc:
            raise CoreUnavailable('Core request disconnected') from exc
        finally: conn.close()
    def state(self,eid): return self._request('GET','/states/'+eid,None)
    def history(self,entities,start,end):
        """Bounded, read-only Recorder history for explicitly bound entities."""
        if not self.history_enabled:raise PermissionError('history disabled')
        allowed=self.inputs
        if (not isinstance(entities,(tuple,list)) or not entities or len(entities)>12 or
            len(set(entities))!=len(entities) or any(e not in allowed for e in entities)):
            raise PermissionError('history entity binding')
        start,end=float(start),float(end)
        if not (start>=0 and end>start and end-start<=6*3600):
            raise ValueError('history window')
        def utc(ts):return datetime.fromtimestamp(ts,timezone.utc).isoformat(timespec='seconds').replace('+00:00','Z')
        query=urlencode({'end_time':utc(end),'filter_entity_id':','.join(entities),
                         'significant_changes_only':'0'})
        path='/core/api/history/period/'+quote(utc(start),safe='')+'?'+query
        conn=self._http('supervisor',80,timeout=4)
        try:
            conn.request('GET',path,None,{'Authorization':'Bearer '+self._token,
                                          'Content-Type':'application/json'})
            r=conn.getresponse()
            if r.status!=200:raise RuntimeError('Recorder history unavailable')
            raw=r.read(4*1024*1024+1)
            if len(raw)>4*1024*1024:raise ValueError('Recorder history response limit')
            rows=json.loads(raw)
            if not isinstance(rows,list) or len(rows)>12:raise ValueError('Recorder history shape')
            result={}
            for group in rows:
                if not isinstance(group,list):raise ValueError('Recorder history shape')
                for state in group:
                    if not isinstance(state,dict) or state.get('entity_id') not in entities:
                        raise ValueError('Recorder history entity mismatch')
                if group:
                    eid=group[0]['entity_id']
                    if eid in result or any(x['entity_id']!=eid for x in group):
                        raise ValueError('Recorder history grouping')
                    previous=None
                    for row in group:
                        raw_time=row.get('last_updated') or row.get('last_changed')
                        if not isinstance(raw_time,str):raise ValueError('Recorder history timestamp')
                        date=datetime.fromisoformat(raw_time)
                        if date.tzinfo is None:raise ValueError('Recorder history timezone')
                        t=date.timestamp()
                        if not start<=t<=end or previous is not None and t<=previous:
                            raise ValueError('Recorder history timestamp order/window')
                        previous=t
                    result[eid]=group
            return result
        finally:conn.close()

    def profile_hourly_statistics(self,start,end):
        """Read seven settled local days of HA Recorder power means in kW."""
        roles=self._profile_roles
        if roles is None:raise PermissionError('profile statistics disabled')
        if set(roles) not in ({'load','ac'},{'load','ac','ev_power'}):raise ValueError('native load and AC bindings required for profile')
        if (type(start) not in (float,int) or type(end) not in (float,int) or
                not isfinite(start) or not isfinite(end) or start%3600 or end%3600 or
                end>time.time() or (end-start)/3600 not in (167,168,169)):
            raise ValueError('profile statistics window')
        local_end=datetime.fromtimestamp(end,ZoneInfo('Australia/Sydney'))
        if (local_end!=local_end.replace(hour=0,minute=0,second=0,microsecond=0) or
                (local_end-timedelta(days=7)).timestamp()!=start):raise ValueError('profile statistics local window')
        ids=list(roles.values())
        utc=lambda t:datetime.fromtimestamp(t,timezone.utc).isoformat()
        with self._ws() as ws:
            def receive():
                raw=ws.recv(timeout=8)
                if len(raw)>1024*1024:raise ValueError('profile statistics response limit')
                reply=json.loads(raw)
                if not isinstance(reply,dict):raise ValueError('profile statistics response')
                return reply
            def result(message):
                ws.send(json.dumps(message,allow_nan=False))
                packet=receive()
                if packet.get('id')!=message['id'] or packet.get('type')!='result' or packet.get('success') is not True:
                    raise RuntimeError('Recorder profile query unavailable')
                return packet.get('result')
            if receive().get('type')!='auth_required':raise PermissionError('profile statistics handshake')
            ws.send(json.dumps({'type':'auth','access_token':self._token}))
            if receive().get('type')!='auth_ok':raise PermissionError('profile statistics authentication')
            # get_statistics_metadata accepts a bounded ID list; unlike
            # list_statistic_ids it doesn't enumerate the home's other entities.
            meta=result({'id':1,'type':'recorder/get_statistics_metadata','statistic_ids':ids})
            if not isinstance(meta,list) or len(meta)!=len(ids):raise ValueError('missing profile statistic metadata')
            identified=set()
            for item in meta:
                if (not isinstance(item,dict) or item.get('statistic_id') not in ids or
                        item['statistic_id'] in identified or item.get('source')!='recorder' or
                        item.get('has_mean') is not True or item.get('unit_class')!='power' or
                        item.get('statistics_unit_of_measurement') not in ('W','kW') or
                        item.get('display_unit_of_measurement') not in ('W','kW')):
                    raise ValueError('invalid profile statistic metadata')
                identified.add(item['statistic_id'])
            # HA converts from the verified power statistic unit to the
            # explicitly requested kW (not the mutable entity display unit).
            raw=result({'id':2,'type':'recorder/statistics_during_period','statistic_ids':ids,
                        'start_time':utc(start),'end_time':utc(end),'period':'hour',
                        'types':['mean'],'units':{'power':'kW'}})
        if not isinstance(raw,dict) or set(raw)!=set(ids):raise ValueError('missing profile statistic series')
        expected=range(int(start),int(end),3600)
        series={}
        for role,entity in roles.items():
            rows=raw[entity]
            if not isinstance(rows,list) or len(rows)!=len(expected):raise ValueError('incomplete profile statistic coverage')
            values=[]
            for t,row in zip(expected,rows):
                if (not isinstance(row,dict) or type(row.get('start')) is not int or type(row.get('end')) is not int or
                        row['start']!=t*1000 or row['end']!=(t+3600)*1000 or
                        type(row.get('mean')) not in (int,float) or not isfinite(row['mean']) or row['mean']<0):
                    raise ValueError('misaligned or invalid profile statistic mean')
                values.append(float(row['mean']))
            series[role]=tuple(values)
        # A configured EV meter must provide its entire aligned series. A
        # setup without the optional EV pair uses measured total load as-is;
        # it makes no synthetic assertion about an unmeasured EV contribution.
        home=([max(0.,load-ev) for load,ev in zip(series['load'],series['ev_power'])]
              if 'ev_power' in roles else series['load'])
        return {'home_ex_ev':[{'start':utc(t),'mean':load} for t,load in zip(expected,home)],
                'ac':[{'start':utc(t),'mean':ac} for t,ac in zip(expected,series['ac'])]}
    def notify(self,service,title,message,target_kind='entity'):
        """Deliver only through an explicitly configured HA notify target."""
        if not self.write_enabled:raise PermissionError('observe-only')
        if not isinstance(service,str) or not re.fullmatch(r'notify\.[a-z0-9_]+',service):
            raise PermissionError('notification target')
        if target_kind=='entity':
            path_service='send_message'
            data={'entity_id':service,'title':title,'message':message}
        elif target_kind=='service':
            # Legacy notify platforms (for example mobile_app) are services,
            # not entities. Restrict the domain and service to this one alias.
            path_service=service.removeprefix('notify.')
            data={'title':title,'message':message}
        else:
            raise PermissionError('notification target kind')
        if not isinstance(title,str) or not isinstance(message,str) or len(message)>500:
            raise ValueError('notification payload')
        return self._service('notify',path_service,data)
    def _service(self,domain,service,data):
        conn=self._http('supervisor',80,timeout=4)
        try:
            conn.request('POST',f'/core/api/services/{domain}/{service}',json.dumps(data,allow_nan=False),
                         {'Authorization':'Bearer '+self._token,'Content-Type':'application/json'})
            r=conn.getresponse()
            if r.status!=200:raise RuntimeError('Core service unavailable')
            raw=r.read(1048576)
            return json.loads(raw) if raw else []
        finally:conn.close()
    def events(self, on_ready=None, include_state=False, idle=False):
        try:
            yield from self._events(on_ready,include_state,idle)
        except Exception as exc:
            # A regular Core shutdown, connection timeout, or temporary proxy
            # response is retryable. Authentication/protocol and coding errors
            # deliberately remain visible rather than loop indefinitely.
            from websockets.exceptions import ConnectionClosed,InvalidStatus
            if isinstance(exc,InvalidStatus) and (exc.response.status_code in (408,429) or exc.response.status_code>=500):
                raise CoreUnavailable('subscription temporarily unavailable') from exc
            if isinstance(exc,ConnectionClosed):
                # Abnormal no-frame closure and normal stop/restart/retry are
                # transport failures; protocol/policy rejection is not.
                code=getattr(exc.rcvd,'code',1006)
                if code not in (1000,1001,1006,1011,1012,1013,1014):raise
                raise CoreUnavailable('subscription disconnected') from exc
            if isinstance(exc,(ConnectionError,TimeoutError,http.client.HTTPException)) or (isinstance(exc,OSError) and not isinstance(exc,PermissionError)):
                raise CoreUnavailable('subscription disconnected') from exc
            raise
    def _events(self,on_ready,include_state,idle):
        with self._ws() as ws:
            def receive(): return json.loads(ws.recv(timeout=20))
            if receive()['type']!='auth_required': raise PermissionError('handshake')
            ws.send(json.dumps(dict(type='auth',access_token=self._token)))
            if receive()['type']!='auth_ok': raise PermissionError('authentication')
            ws.send(json.dumps(dict(type='subscribe_events',id=1,event_type='state_changed')))
            ack=receive()
            if (ack.get('type'),ack.get('id'),ack.get('success'))!=('result',1,True):
                raise RuntimeError('subscription')
            if on_ready: on_ready()
            while True:
                try:packet=json.loads(ws.recv(timeout=1)) if idle else receive()
                except TimeoutError:
                    if not idle:raise
                    yield None
                    continue
                if packet.get('type')!='event' or packet.get('id')!=1: continue
                event=packet['event']
                if event['event_type']!='state_changed': continue
                eid=event['data']['entity_id']
                if eid in self.inputs|self._ids: yield (eid,event['data'].get('new_state')) if include_state else eid


