"""Offline host boundary. Only paired raw confirmed states confer exception authority."""
from datetime import datetime, timezone
from dataclasses import replace
from math import isfinite
from forecaster import ForecastProvider, ForecastSettings, ForecastInputs
from runtime_types import Signal, Plant

def iso(t): return datetime.fromtimestamp(t,timezone.utc).isoformat()

def raw_pair(now,buy,fit):
    slot=int(now//300)*300
    def stamp(x):
        d=datetime.fromisoformat(x)
        if d.utcoffset() is None: raise ValueError
        return d.timestamp()
    def leg(event):
        a=event['attributes']
        if (a['estimate'] is not False or a['data_source']!='polling'
            or stamp(a['start_time'])!=slot or stamp(a['end_time'])!=slot+300):
            raise ValueError
        issued=stamp(event['last_updated'])
        value=float(event['state'])
        if not isfinite(value) or not 0<=now-issued<420: raise ValueError
        return value,issued
    try:
        b,t=leg(buy)
        f,u=leg(fit)
        if f>=b:raise ValueError('incoherent confirmed price pair')
        return Signal(slot,b,f,issued=min(t,u))
    except (KeyError,TypeError,ValueError,OverflowError,AttributeError):
        return Signal(slot,0.,0.,confirmed=False,fault=True)

class HostForecast:
    def __init__(self,inputs,clock,total_load_kw,settings=ForecastSettings()):
        self.i,self.clock,self.load=inputs,clock,total_load_kw
        self.settings=replace(settings,cadence_seconds=300)
    def snapshot(self,slot):
        i=self.i
        now=self.clock()
        if (self.load is not None and (not isfinite(self.load) or self.load<0)) or not i.pv_issued_at:
            raise ValueError('missing measurement or issuance')
        if i.load_profile_as_of>now: raise ValueError('future load profile')
        out=ForecastProvider(i,self.settings,clock=self.clock).snapshot(slot)
        out['measurements']['load_ac_kw']=self.load
        out['schema_version']='1.0'
        meta=out['forecast_metadata']
        end=datetime.fromisoformat(out['slots'][-1]['start']).timestamp()+out['slots'][-1]['duration_hours']*3600
        if i.pv_forecast_valid_until<end or max(t for t,_ in i.raw_pv_points)+900<end:
            raise ValueError('incomplete PV horizon')
        meta.update(physical_horizon_end=iso(end),load_profile_as_of=iso(i.load_profile_as_of),
                    load_issued_at=iso(i.observed_at))
        # Reconstruct only source boundaries. Forecast generation time and training age are distinct.
        edges={slot,end}
        for legs in (i.import_price_intervals,i.export_price_intervals):
            prev=None
            for a,b,v in legs:
                if b<=a or a%300 or b%300 or (v is not None and not isfinite(v)) or (prev is not None and a<prev):
                    raise ValueError('price interval')
                prev=b
                edges.update(t for t in (a,b) if slot<t<end)
        edges=sorted(edges)
        meta['amber_intervals']=[dict(start=iso(a),end=iso(b),
            import_aud_kwh=ForecastProvider._interval_value(i.import_price_intervals,a),
            export_aud_kwh=ForecastProvider._interval_value(i.export_price_intervals,a))
            for a,b in zip(edges,edges[1:])]
        return out

class Simulator:
    def __init__(self,clock): self.clock=clock
    def observe(self):
        t=self.clock()
        def event(v):
            return dict(state=str(v),last_updated=iso(t),attributes=dict(start_time=iso(t),
                end_time=iso(t+300),estimate=False,data_source='polling'))
        return Plant(t,.6,.15,.2,raw_pair(t,event(.2),event(.06)))
    def snapshot(self,slot):
        from forecaster import ForecastInputs
        end=slot+30*3600
        def prices(v):
            return tuple((a,min(a+(300 if a<slot+1800 else 1800),end),v)
                         for a in [*range(slot,slot+1800,300),*range(slot+1800,end,1800)])
        inputs=ForecastInputs(observed_at=slot,soc=.6,pv_net_ac_kw=0.,
            raw_pv_points=tuple((a,0.) for a in range(slot,end+1,1800)),
            pv_issued_at=slot,pv_forecast_valid_until=end,load_profile_kw=(.4,)*24,
            load_profile_as_of=slot-3600,base_load_kw=.4,price_issued_at=slot,
            import_price_intervals=prices(.2),export_price_intervals=prices(.06))
        return HostForecast(inputs,self.clock,.4).snapshot(slot)
