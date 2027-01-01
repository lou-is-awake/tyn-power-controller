"""Allowlisted Home Assistant Supervisor proxy adapter for the HA App."""
import http.client
import json
import os
import re
from runtime_types import HA, MODES

def _connect():
    from websockets.sync.client import connect
    return connect('ws://supervisor/core/websocket',proxy=None,open_timeout=4,close_timeout=2)

def live(bindings, inputs, *, write_enabled=False, token=None):
    """Construct an API client. Writes are denied unless the install is in its
    explicit post-handover commissioning phase."""
    return Supervisor(bindings, inputs, http=http.client.HTTPConnection, ws=_connect,
                      token=os.environ.get("SUPERVISOR_TOKEN") if token is None else token,
                      write_enabled=write_enabled)

class Supervisor:
    def __init__(self,bindings,inputs,*,http,ws,token,write_enabled=False):
        if not token or not re.fullmatch(r'[A-Za-z0-9._~+/=-]+',token):
            raise ValueError('token')
        self._http,self._ws,self._token=http,ws,token
        self.write_enabled=bool(write_enabled)
        self.inputs=frozenset(inputs)
        if not all(re.fullmatch(r'(zone|weather|sensor|binary_sensor|switch|number|select|input_boolean|input_number|input_text|input_select|input_datetime)\.[a-z0-9_]+',k) for k in self.inputs):
            raise ValueError('input binding')
        self._ids=frozenset(bindings.values()) if bindings else frozenset()
        self.gateway=HA(self._request,bindings,MODES) if bindings else None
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
            if r.status!=200: raise RuntimeError('Core unavailable')
            obj=json.loads(r.read(1048576))
            if method=='GET' and '/states/'+obj['entity_id']!=path: raise ValueError('mismatched state')
            return obj
        finally: conn.close()
    def state(self,eid): return self._request('GET','/states/'+eid,None)
    def publish_ev(self,topic,payload,*,retain):
        """Publish only the two fixed app-owned EV reporting topics."""
        if not self.write_enabled:raise PermissionError('observe-only')
        if topic not in {'homeassistant/sensor/tyn_ev_power/config',
                         'homeassistant/sensor/tyn_ev_energy/config',
                         'tyn/ev/state'} or type(retain) is not bool:
            raise PermissionError('EV reporting topic')
        if not isinstance(payload,str) or len(payload)>2048:raise ValueError('EV payload')
        return self._service('mqtt','publish',{'topic':topic,'payload':payload,'qos':1,'retain':retain})
    def notify(self,service,title,message):
        """Deliver one text event to one explicitly configured notify target."""
        if not self.write_enabled:raise PermissionError('observe-only')
        if not isinstance(service,str) or not re.fullmatch(r'notify\.[a-z0-9_]+',service):
            raise PermissionError('notification target')
        if not isinstance(title,str) or not isinstance(message,str) or len(message)>500:
            raise ValueError('notification payload')
        return self._service('notify','send_message',{'entity_id':service,'title':title,'message':message})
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
            if type(exc).__module__.startswith('websockets.exceptions'):
                raise ConnectionError('subscription disconnected') from exc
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


