"""Verbatim extraction of the previous app's pure forecast provider. No engine imports."""
from dataclasses import dataclass, asdict
from datetime import datetime, timezone, timedelta
from typing import Protocol, TypedDict, Mapping
from math import isfinite, sin, cos, asin, atan2, tan, exp, pi
from zoneinfo import ZoneInfo

def _finite(value):
    return isinstance(value,(int,float)) and not isinstance(value,bool) and isfinite(float(value))

EV_SCHEDULE_DAYS=("mon","tue","wed","thu","fri","sat","sun")
DEFAULT_EV_SCHEDULE_RULES=tuple((day,False,"21:00",2.0) for day in EV_SCHEDULE_DAYS)

class Period(TypedDict):
    start:str
    duration_hours:float
    pv_dc_kw:float  # legacy wire key for NET_AC
    load_ac_kw:float
    reserve_soc:float

class Snapshot(TypedDict):
    schema_version:str
    snapshot_id:str
    as_of:str
    observed_at:str
    external_authority:str
    measurements:dict
    slots:list[Period]
    forecast_metadata:dict

class ForecastPort(Protocol):
    def snapshot(self, slot:int) -> Snapshot: ...

@dataclass(frozen=True)
class ForecastSettings:
    """App-owned forecast settings. Values are deliberately site-neutral."""
    timezone_name:str="Australia/Sydney"
    cadence_seconds:int=1800
    horizon_hours:float=30.
    reserve_soc:float=.15
    base_load_profile_kw:tuple[float,...]=(0.45,)*24
    base_profile_enabled:bool=True
    elevated_load_enabled:bool=True
    pv_shading_enabled:bool=True
    pv_adaptive_enabled:bool=True
    pv_shading_horizon_azimuth_deg:tuple[float,...]=(255,265,275,285,295,305,315,325,335,345)
    pv_shading_horizon_altitude_deg:tuple[float,...]=(16,17,21,24,27,29,29,25,20,18)
    ac_cutoff_hour:int=7
    ac_cutoff_minute:int=30
    ac_max_kw:float=3.
    ac_cooling_allowance_hours:float=1.5
    ac_sustain_kw:float=2.5
    # day-mask bit 0=Monday; local start/end minute, mode, expected kW
    ac_schedule_rules:tuple[tuple[int,int,int,str,float],...]=()
    # day, enabled, Sydney-local HH:mm, elapsed duration hours. The dashboard
    # wire contract uses seven objects; persistence normalizes them here.
    ev_schedule_rules:tuple[tuple[str,bool,str,float],...]=DEFAULT_EV_SCHEDULE_RULES
    ev_power_cap_kw:float=7.3
    # Weekly forecasts use the same calibrated charger estimate as one-off
    # planning; the cap above remains only the physical forecast ceiling.
    ev_schedule_kw:float=6.053

    def __post_init__(self):
        ZoneInfo(self.timezone_name)
        if self.cadence_seconds not in (300,1800): raise ValueError("cadence_seconds must be 300 or 1800")
        if not 1<=self.horizon_hours<=48 or not 0<=self.reserve_soc<=1: raise ValueError("forecast horizon/reserve")
        if len(self.base_load_profile_kw)!=24 or any(not _finite(x) or x<0 for x in self.base_load_profile_kw): raise ValueError("base load profile")
        if len(self.pv_shading_horizon_azimuth_deg)!=len(self.pv_shading_horizon_altitude_deg): raise ValueError("shading profile")
        if (not 0<=self.ac_max_kw<=12 or not 0<=self.ev_power_cap_kw<=12 or
                not _finite(self.ev_schedule_kw) or not 0<=self.ev_schedule_kw<=7.3): raise ValueError("load caps")
        raw=self.ev_schedule_rules
        if not isinstance(raw,(list,tuple)) or len(raw)!=7:raise ValueError("EV weekly schedule must contain seven rows")
        normalized=[]
        for index,row in enumerate(raw):
            if isinstance(row,dict):
                if set(row)!={"day","enabled","start_local","duration_hours"}:raise ValueError("EV weekly row fields")
                day,enabled,start,duration=(row["day"],row["enabled"],row["start_local"],row["duration_hours"])
            elif isinstance(row,(list,tuple)) and len(row)==4:
                day,enabled,start,duration=row
            else:raise ValueError("invalid EV weekly row")
            if day!=EV_SCHEDULE_DAYS[index] or type(enabled) is not bool:raise ValueError("EV weekly days must be Monday through Sunday and enabled must be boolean")
            if not isinstance(start,str) or not __import__("re").fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d",start):raise ValueError("EV start_local must be HH:mm")
            hour,minute=(int(x) for x in start.split(":"))
            if minute not in (0,15,30,45):raise ValueError("EV start_local must use a 15-minute boundary")
            if not _finite(duration) or not .5<=float(duration)<=24 or abs(float(duration)*2-round(float(duration)*2))>1e-9:raise ValueError("EV duration must be 0.5–24 hours in 0.5-hour steps")
            normalized.append((day,enabled,start,float(duration)))
        object.__setattr__(self,"ev_schedule_rules",tuple(normalized))

@dataclass(frozen=True)
class ForecastInputs:
    """Coherent, already-read observations. No HA access or command authority."""
    observed_at:float
    soc:float
    pv_net_ac_kw:float|None
    raw_pv_points:tuple[tuple[float,float],...]
    load_profile_kw:tuple[float,...]
    load_profile_as_of:float
    pv_issued_at:float=0.
    pv_forecast_valid_until:float=0.
    load_profile_complete_days:int=7
    load_profile_excludes_ev:bool=True
    load_profile_excludes_ac:bool=True
    base_load_kw:float|None=None
    elevated_loads:tuple[tuple[str,float,float,float],...]=() # id,start,end,kW increment
    ac_intervals:tuple[tuple[float,float,float,str],...]=() # start,end,kW,heating/cooling/sustain
    meter_windows:tuple=()
    ac_observed_phase:str="Off"
    ac_manual_override_until:float=0.
    ac_manual_override_mode:str="none"
    ac_evening_continuation:bool=False
    ac_heating_expected:bool=False
    ac_cooling_expected:bool=False
    ac_sustain_expected:bool=False
    ac_heating_weather_ok:bool=False
    ac_cooling_weather_ok:bool=False
    ac_cooling_start:float=0.
    ev_plan_start:float=0.
    ev_plan_end:float=0.
    ev_plan_kw:float=0.
    ev_plan_committed:bool=False
    ev_plan_expires_at:float=0.
    ev_active:bool=False
    ev_power_kw:float=0.
    ev_session_started_at:float=0.
    ev_session_energy_start_kwh:float|None=None
    ev_meter_energy_kwh:float|None=None
    ev_plan_notification_sent:bool=False
    ev_active_until:float=0.
    reserve_soc:float|None=None
    latitude_deg:float|None=None
    longitude_deg:float|None=None
    pv_shade_factors:tuple[tuple[float,float],...]=() # timestamp, site-specific factor
    cloud_factors:tuple[tuple[float,float],...]=() # timestamp, valid forecast factor only
    learned_pv_reduction:float=0.
    learned_pv_as_of:float=0.
    learned_pv_valid:bool=False
    learned_pv_consecutive_points:int=0
    learned_pv_source:str=""
    learned_pv_qualification:str="not evaluated"
    physical_factor:float=1.
    physical_factor_as_of:float=0.
    physical_input_available:bool=True
    import_price_intervals:tuple[tuple[float,float,float],...]=()
    export_price_intervals:tuple[tuple[float,float,float],...]=()
    price_issued_at:float=0.
    external_authority:str="NORMAL"
    # Separate the timestamp of the real SOC sample from the source-owned
    # validity lease. Normally this is observed_at + 120s. The native host may
    # extend eligibility only while its existing same-plant battery-power
    # proxy remains fresh. This never rewrites the actual SOC timestamp.
    observation_valid_until:float|None=None

class Forecast:
    """Pure provider used by Forecast.snapshot(slot); never reads HA or writes commands.

    PV input is explicitly NET_AC. Base load is AC and excludes EV and AC when
    those overlays are enabled. Planned EV and AC are then added once each.
    """
    schema_version="tyn.forecast.v1"
    def __init__(self, inputs:ForecastInputs, settings:ForecastSettings=ForecastSettings(), *, clock=None):
        self.inputs,self.settings=inputs,settings
        self.clock=clock or (lambda: datetime.now(timezone.utc).timestamp())
        self.zone=ZoneInfo(settings.timezone_name)

    @staticmethod
    def _at(points, t, default=None):
        valid=[(float(a),float(v)) for a,v in points if _finite(a) and _finite(v)]
        if not valid: return default
        valid.sort()
        if t<=valid[0][0]: return valid[0][1]
        if t>=valid[-1][0]: return valid[-1][1]
        for (a,x),(b,y) in zip(valid,valid[1:]):
            if a<=t<=b: return x+(y-x)*(t-a)/(b-a)
        return default

    @staticmethod
    def _interval_value(intervals,t,default=None):
        # Half-open intervals preserve native 5/30 minute source cadence.
        for a,b,v in intervals:
            if a<=t<b and _finite(v): return float(v)
        return default

    def _shade_factor(self, t):
        i=self.inputs; s=self.settings
        explicit=self._at(i.pv_shade_factors,t,None)
        if explicit is not None: return max(0.,min(1.,explicit)) if s.pv_shading_enabled else 1.
        if not s.pv_shading_enabled or i.latitude_deg is None or i.longitude_deg is None: return 1.
        if not (-90<=i.latitude_deg<=90 and -180<=i.longitude_deg<=180): raise ValueError("invalid site coordinates")
        # Match the legacy HA shade macro's NOAA solar-position model. Geometry
        # is read from zone.home by the native composition root; no site value
        # is bundled and no persistent legacy helper is required.
        lat=i.latitude_deg*pi/180; lon=i.longitude_deg
        tc=(t/86400+2440587.5-2451545)/36525
        lm=(280.46646+tc*(36000.76983+.0003032*tc))%360
        ma=357.52911+tc*(35999.05029-.0001537*tc)
        ec=.016708634-tc*(.000042037+.0000001267*tc)
        cc=(sin(ma*pi/180)*(1.914602-tc*(.004817+.000014*tc))+
            sin(2*ma*pi/180)*(.019993-.000101*tc)+sin(3*ma*pi/180)*.000289)
        lam=(lm+cc-.00569-.00478*sin((125.04-1934.136*tc)*pi/180))*pi/180
        eps0=23+(26+(21.448-tc*(46.815+tc*(.00059-tc*.001813)))/60)/60
        eps=(eps0+.00256*cos((125.04-1934.136*tc)*pi/180))*pi/180
        dec=asin(max(-1.,min(1.,sin(eps)*sin(lam))))
        y=tan(eps/2)**2
        eot=4*180/pi*(y*sin(2*lm*pi/180)-2*ec*sin(ma*pi/180)+
            4*ec*y*sin(ma*pi/180)*cos(2*lm*pi/180)-.5*y*y*sin(4*lm*pi/180)-
            1.25*ec*ec*sin(2*ma*pi/180))
        solar_min=(((t%86400)/60+eot+4*lon)%1440+1440)%1440
        ha=(solar_min/4-180)*pi/180
        alt=asin(max(-1.,min(1.,sin(lat)*sin(dec)+cos(lat)*cos(dec)*cos(ha))))*180/pi
        az=(atan2(sin(ha),cos(ha)*sin(lat)-tan(dec)*cos(lat))*180/pi+180)%360
        if not (ha>0 and az<=345): return 1.
        horizon=s.pv_shading_horizon_altitude_deg[0]
        if az>=s.pv_shading_horizon_azimuth_deg[-1]:
            horizon=s.pv_shading_horizon_altitude_deg[-1]
        elif az>s.pv_shading_horizon_azimuth_deg[0]:
            for j,(left,right) in enumerate(zip(s.pv_shading_horizon_azimuth_deg,
                                                s.pv_shading_horizon_azimuth_deg[1:])):
                if left<=az<right:
                    a=s.pv_shading_horizon_altitude_deg[j]
                    b=s.pv_shading_horizon_altitude_deg[j+1]
                    horizon=a+(b-a)*(az-left)/(right-left)
                    break
        x=max(-60.,min(60.,(horizon-alt)/3.25))
        return .1+.9/(1.+exp(x))

    def _base_kw(self, t):
        i=self.inputs; s=self.settings
        if not s.base_profile_enabled: return max(0.,float(i.base_load_kw or 0.))
        profile=i.load_profile_kw or s.base_load_profile_kw
        if len(profile)!=24 or any(not _finite(x) or x<0 for x in profile): raise ValueError("invalid hourly load profile")
        local=datetime.fromtimestamp(t,self.zone)
        return float(profile[local.hour])

    def _ac_kw(self, t):
        i=self.inputs; s=self.settings; local=datetime.fromtimestamp(t,self.zone)
        cutoff=local.replace(hour=s.ac_cutoff_hour,minute=s.ac_cutoff_minute,second=0,microsecond=0)
        if i.ac_manual_override_until>t and i.ac_manual_override_mode=='off':return 0.
        for start,stop,power in i.meter_windows:
            if start<=t<stop:return min(power,s.ac_max_kw)
        if t>=cutoff.timestamp() and local.hour<17: return 0.
        if i.ac_manual_override_until>t:
            if i.ac_manual_override_mode=="off": return 0.
            if i.ac_manual_override_mode not in ("none","on"): raise ValueError("invalid AC manual override mode")
            # A user override preserves explicit host intervals and may bypass
            # weather eligibility, while remaining bounded by the hard cutoff.
            for a,b,kw,_kind in i.ac_intervals:
                if a<=t<b: return min(s.ac_max_kw,max(0.,float(kw)))
            if i.ac_manual_override_mode!="on": return 0.
        phase=i.ac_observed_phase.lower()
        observed=phase in ("high","low","heating","heating high","heating low")
        active=observed or i.ac_heating_expected or i.ac_cooling_expected or i.ac_sustain_expected or i.ac_evening_continuation
        for a,b,kw,kind in i.ac_intervals:
            if a<=t<b and active:
                if kind=="heating" and not (i.ac_heating_expected or phase.startswith("heating")): continue
                if kind=="cooling" and not (i.ac_cooling_expected or phase in ("high","low")): continue
                if kind=="sustain" and not (i.ac_sustain_expected or i.ac_cooling_expected): continue
                return min(s.ac_sustain_kw if kind=="sustain" else s.ac_max_kw,max(0.,float(kw)))
        minute=local.hour*60+local.minute
        for mask,start,end,kind,kw in s.ac_schedule_rules:
            previous=(minute<end and start>end)
            weekday=(local.weekday()-1)%7 if previous else local.weekday()
            active=bool(mask & (1<<weekday)) and ((start<=minute<end) if start<=end else (minute>=start or minute<end))
            if not active: continue
            if kind=="heating" and not (i.ac_manual_override_mode=="on" or (i.ac_heating_expected and i.ac_heating_weather_ok) or phase.startswith("heating")): continue
            if kind=="cooling" and not (i.ac_manual_override_mode=="on" or i.ac_cooling_expected or phase in ("high","low")): continue
            if kind=="sustain" and not (i.ac_manual_override_mode=="on" or i.ac_cooling_expected): continue
            return min(s.ac_sustain_kw if kind=="sustain" else s.ac_max_kw,max(0.,float(kw)))
        if i.ac_cooling_start and t<i.ac_cooling_start+s.ac_cooling_allowance_hours*3600 and (i.ac_cooling_expected or phase in ("high","low")):
            return min(s.ac_max_kw,1.)
        return 0.

    def _oneoff_ev_window(self):
        i=self.inputs
        if not i.ev_plan_committed:return None
        try:
            start=float(i.ev_plan_start);end=float(i.ev_plan_end)
            expiry=float(i.ev_plan_expires_at or 0.)
            if expiry:end=min(end,expiry)
            if not (_finite(start) and _finite(end) and start<end):return None
            return (start,end)
        except (TypeError,ValueError,OverflowError):return None

    @staticmethod
    def _resolve_sydney_start(day,start_local):
        """Resolve a local wall start only when it maps to exactly one instant."""
        naive=datetime.strptime(f"{day.isoformat()} {start_local}","%Y-%m-%d %H:%M")
        zone=ZoneInfo("Australia/Sydney");candidates={}
        for fold in (0,1):
            aware=naive.replace(tzinfo=zone,fold=fold)
            epoch=aware.timestamp()
            roundtrip=datetime.fromtimestamp(epoch,zone)
            if roundtrip.replace(tzinfo=None)==naive:candidates[round(epoch,6)]=epoch
        if not candidates:
            raise ValueError(f"EV weekly start {start_local} does not exist in Australia/Sydney on {day.isoformat()} (DST gap)")
        if len(candidates)>1:
            raise ValueError(f"EV weekly start {start_local} is ambiguous in Australia/Sydney on {day.isoformat()} (DST fold)")
        return next(iter(candidates.values()))

    def _weekly_ev_occurrence_report(self,start,end):
        """Return scheduled intervals plus explicit DST omissions for a span."""
        start=float(start);end=float(end)
        if not end>start:return (),(),()
        zone=ZoneInfo("Australia/Sydney")
        first=datetime.fromtimestamp(start,zone).date()-timedelta(days=1)
        last=datetime.fromtimestamp(end,zone).date()
        rows={day:(enabled,local,duration) for day,enabled,local,duration in self.settings.ev_schedule_rules}
        oneoff=self._oneoff_ev_window();out=[];issues=[];overridden=[];day=first
        while day<=last:
            key=EV_SCHEDULE_DAYS[day.weekday()]
            enabled,local,duration=rows[key]
            if enabled:
                try:a=self._resolve_sydney_start(day,local)
                except ValueError as exc:
                    day_start=datetime.combine(day,datetime.min.time()).replace(tzinfo=zone).timestamp()
                    day_end=(datetime.combine(day,datetime.min.time()).replace(tzinfo=zone)+timedelta(days=1)).timestamp()
                    if start<day_end and end>day_start:issues.append(str(exc))
                    day+=timedelta(days=1)
                    continue
                b=a+float(duration)*3600.
                if a<end and b>start:
                    # The explicit one-off owns an entire overlapping weekly
                    # occurrence. Never sum the two planning assumptions.
                    if oneoff is None or not (a<oneoff[1] and b>oneoff[0]):out.append((a,b))
                    else:overridden.append(f"{day.isoformat()} {local}: weekly occurrence superseded by committed one-off EV plan")
            day+=timedelta(days=1)
        return tuple(sorted(out)),tuple(issues),tuple(overridden)

    def _weekly_ev_occurrences(self,start,end):
        """Valid full elapsed-time intervals; DST omissions are exposed separately."""
        return self._weekly_ev_occurrence_report(start,end)[0]

    def planned_ev_schedule(self,start=None,end=None):
        """Effective forecast-only plan windows and completeness for engine Q4."""
        i=self.inputs;now=float(self.clock())
        if start is None:start=now
        if end is None:
            end=min(float(i.pv_forecast_valid_until or 0.),
                    max((float(t)+900. for t,_ in i.raw_pv_points),default=0.))
        start=float(start);end=float(end)
        recurring,issues,overridden=self._weekly_ev_occurrence_report(start,end)
        windows=list(recurring)
        oneoff=self._oneoff_ev_window()
        if oneoff is not None and oneoff[1]>now and oneoff[0]<end and oneoff[1]>start:
            windows.append(oneoff)
        return {"windows":tuple(sorted(windows)),"complete":not issues,
                "issues":issues,"overridden":overridden}

    def planned_ev_windows(self,start=None,end=None):
        """Effective forecast-only EV plan windows, as full epoch-second pairs.

        These are the same occurrences represented by load in provider rows.
        No charger command or one-off plan state is created or changed here.
        """
        return self.planned_ev_schedule(start,end)["windows"]

    def _ev_kw(self,t,weekly=()):
        i=self.inputs; s=self.settings
        live=0.
        lease_end=min(i.ev_active_until or i.observed_at+1800,i.observed_at+1800)
        if i.ev_active and i.observed_at<=t<lease_end:
            live=min(s.ev_power_cap_kw,max(0.,float(i.ev_power_kw)))
        plan_valid=(i.ev_plan_committed and i.ev_plan_start<=t<i.ev_plan_end and
                    not (i.ev_plan_expires_at and t>=i.ev_plan_expires_at))
        if plan_valid:return max(live,min(s.ev_power_cap_kw,max(0.,float(i.ev_plan_kw))))
        recurring=s.ev_schedule_kw if any(a<=t<b for a,b in weekly) else 0.
        # A projected session may continue after a committed endpoint only
        # when genuinely fresh post-end observation supports it. A stale
        # state learned before the planned endpoint cannot extend the plan.
        # A separate, unshadowed weekly occurrence may still be forecast.
        post_end_observed=(i.ev_plan_committed and t>=i.ev_plan_end and
                           i.observed_at>=i.ev_plan_end and i.ev_active)
        if i.ev_plan_committed and t>=i.ev_plan_end and not post_end_observed:return recurring
        return max(live,recurring)

    def _ev_average_kw(self,start,end,weekly=None):
        """Integrate EV contribution inside one unchanged provider interval.

        EV timestamps describe power-time overlap; they are not telemetry or
        price row boundaries. Keeping the source row intact preserves the
        current confirmed Amber interval and the executor's integer-minute
        duration conversion while still conserving EV kWh.
        """
        start=float(start);end=float(end)
        if not end>start:return 0.
        i=self.inputs; edges={start,end}
        if weekly is None:weekly=self._weekly_ev_occurrences(start,end)
        for a,b in weekly:
            if start<a<end:edges.add(a)
            if start<b<end:edges.add(b)
        # Match _ev_kw's effective lease, including a missing or longer raw lease.
        lease_end=min(i.ev_active_until or i.observed_at+1800,i.observed_at+1800)
        for edge in (i.ev_plan_start,i.ev_plan_end,i.ev_plan_expires_at,
                     i.observed_at,lease_end):
            if _finite(edge) and start<float(edge)<end:edges.add(float(edge))
        points=sorted(edges);energy=0.
        for a,b in zip(points,points[1:]):
            energy+=self._ev_kw((a+b)/2,weekly)*(b-a)/3600.
        return energy/((end-start)/3600.)

    def _pv_kw(self,t):
        i=self.inputs; s=self.settings
        measured=max(0.,float(i.pv_net_ac_kw)) if i.pv_net_ac_kw is not None else 0.
        raw=self._at(i.raw_pv_points,t,measured)
        if raw is None: raw=0.
        shade=self._shade_factor(t)
        cloud=self._at(i.cloud_factors,t,1.)
        # Cloud attenuation is consumed only when the upstream source provides a
        # valid forecast factor. No inferred or actual-weather adjustment here.
        learned=self._learned_pv_reduction(t)
        factor_valid=(i.physical_factor_as_of<=t and 0<=t-i.physical_factor_as_of<=30*86400 and
                      _finite(i.physical_factor) and 0<float(i.physical_factor)<=1.5)
        factor=float(i.physical_factor) if factor_valid else 1.0
        return max(0.,float(raw)*shade*max(0.,min(1.,float(cloud)))*(1.-learned)*factor)

    def _learned_pv_reduction(self,t):
        i=self.inputs;s=self.settings
        valid=(s.pv_adaptive_enabled and i.learned_pv_valid and
               i.learned_pv_consecutive_points>=3 and i.learned_pv_as_of<=t and
               datetime.fromtimestamp(t,self.zone).date()==datetime.fromtimestamp(i.learned_pv_as_of,self.zone).date())
        return max(0.,min(.7,float(i.learned_pv_reduction))) if valid else 0.

    def snapshot(self, slot:int)->Snapshot:
        i,s=self.inputs,self.settings; now=float(self.clock())
        if not i.physical_input_available: raise ValueError("physical forecast input unavailable")
        if not _finite(i.soc) or not 0<=i.soc<=1: raise ValueError("invalid SOC")
        if i.reserve_soc is not None and (not _finite(i.reserve_soc) or not 0<=i.reserve_soc<=1): raise ValueError("invalid reserve SOC")
        if not _finite(i.observed_at) or i.observed_at>now: raise ValueError("stale plant observation")
        observation_valid_until=(i.observation_valid_until if i.observation_valid_until is not None
                                 else i.observed_at+120.)
        if (not _finite(observation_valid_until) or observation_valid_until<=i.observed_at or
                now>=observation_valid_until): raise ValueError("stale plant observation")
        if i.pv_issued_at and i.pv_issued_at>now: raise ValueError("PV forecast provenance future")
        if not i.raw_pv_points: raise ValueError("PV forecast unavailable")
        # Recorder completeness is a learning-quality signal, not a plant
        # authority gate. A dated seed/current explicit base-load estimate can
        # support this forecast while first-week learning continues.
        if i.load_profile_as_of>now: raise ValueError("future base load profile")
        if int(slot)!=slot or slot%300: raise ValueError("slot must align to five minutes")
        # Native EV session ownership is supplied by the configured HA meter.
        # Forecasting never recreates a second load-minus-AC detector.
        step=s.cadence_seconds
        # The horizon is the timestamped source bridge, never a synthetic
        # fixed 30-hour/360-slot window and never extrapolated past Solcast.
        bridge_end=min(float(i.pv_forecast_valid_until or 0.),
                       max((float(t)+900. for t,_ in i.raw_pv_points),default=0.))
        if bridge_end<=slot: raise ValueError("PV forecast has no current physical bridge")
        weekly_ev,ev_schedule_issues,ev_schedule_overridden=self._weekly_ev_occurrence_report(slot,bridge_end)
        # Preserve source-native boundaries: the confirmed live Amber leg is
        # usually 5m, forecast tariff legs may be 30m, and Solcast PV points
        # are half-hourly. No synthetic 5m rows are invented across 30m data.
        edges={float(slot),float(bridge_end)}
        # EV power-time is integrated inside source rows below. Only plan
        # boundaries aligned to the engine's five-minute grid may also define
        # a full, integral engine interval (for example a future 15-minute
        # commitment); telemetry arrival and active-lease times never split a
        # current confirmed price/source row, and no fractional engine rows
        # are created.
        for edge in (i.ev_plan_start,i.ev_plan_end,i.ev_plan_expires_at):
            if (_finite(edge) and slot<float(edge)<bridge_end and
                    abs((float(edge)-slot)/300.-round((float(edge)-slot)/300.))<1e-8):
                edges.add(float(edge))
        for t,_ in i.raw_pv_points:
            for edge in (float(t)-900.,float(t)+900.):
                if slot<edge<bridge_end:edges.add(edge)
        for legs in (i.import_price_intervals,i.export_price_intervals):
            for a,b,_ in legs:
                if slot<a<bridge_end:edges.add(float(a))
                if slot<b<bridge_end:edges.add(float(b))
        edges=sorted(edges)
        if len(edges)<2: raise ValueError("PV forecast has no complete current interval")
        rows=[]; price_rows=[]
        for n,(t,period_end) in enumerate(zip(edges,edges[1:])):
            local=datetime.fromtimestamp(t,self.zone)
            base=self._base_kw(t) if i.load_profile_excludes_ac else max(0.,float(i.base_load_kw or 0.))
            elevated=0.
            if s.elevated_load_enabled:
                active={}
                for ident,a,b,kw in i.elevated_loads:
                    if ident and a<=t<b: active[ident]=max(active.get(ident,0.),max(0.,float(kw)))
                elevated=sum(active.values()) # duplicate IDs collapse; distinct plans add
            ac=self._ac_kw(t)
            ev=self._ev_average_kw(t,period_end,weekly_ev) if i.load_profile_excludes_ev else 0.
            pv=self._pv_kw(t)
            rows.append(dict(start=datetime.fromtimestamp(t,timezone.utc).isoformat(),duration_hours=(period_end-t)/3600,
                pv_dc_kw=pv,load_ac_kw=max(0.,base+elevated+ac+ev),reserve_soc=float(i.reserve_soc if i.reserve_soc is not None else s.reserve_soc)))
            buy=self._interval_value(i.import_price_intervals,t,None); fit=self._interval_value(i.export_price_intervals,t,None)
            if buy is not None and fit is not None:
                price_rows.append(dict(start=datetime.fromtimestamp(t,timezone.utc).isoformat(),
                    end=datetime.fromtimestamp(period_end,timezone.utc).isoformat(),import_aud_kwh=buy,export_aud_kwh=fit,slot_overlaps=[[n,1.]]))
        iso=lambda x:datetime.fromtimestamp(x,timezone.utc).isoformat()
        m=dict(timestamp=iso(i.observed_at),soc=float(i.soc),
            pv_dc_kw=(max(0.,float(i.pv_net_ac_kw)) if i.pv_net_ac_kw is not None else None),
            load_ac_kw=max(0.,float(i.base_load_kw or 0.)),charge_limit_dc_kw=16.8,discharge_limit_dc_kw=19.2,
            grid_import_limit_ac_kw=12.,grid_export_limit_ac_kw=10.)
        ev_active=i.ev_active
        ev_status="active" if ev_active else ("committed" if i.ev_plan_committed and i.ev_plan_end>now and (not i.ev_plan_expires_at or now<i.ev_plan_expires_at) else "expired_or_idle")
        physical_end=datetime.fromisoformat(rows[-1]["start"]).timestamp()+float(rows[-1]["duration_hours"])*3600
        raw_current=self._at(i.raw_pv_points,slot,None)
        adaptive_reduction=self._learned_pv_reduction(slot)
        metadata=dict(pv_issued_at=iso(i.pv_issued_at or i.observed_at),load_issued_at=iso(i.load_profile_as_of),price_issued_at=iso(i.price_issued_at) if i.price_issued_at else None,
            physical_horizon_end=iso(physical_end),pv_boundary="NET_AC",pv_measurement_boundary="NET_AC",load_boundary="AC",
            refill_horizon_complete=bool(i.pv_forecast_valid_until and i.pv_forecast_valid_until>=physical_end),
            load_profile_quality={"complete_days":i.load_profile_complete_days,"as_of":iso(i.load_profile_as_of),
                "qualified":bool(i.load_profile_complete_days>=7 and 0<=now-i.load_profile_as_of<=8*86400)},
            physical_factor_quality={"as_of":iso(i.physical_factor_as_of) if i.physical_factor_as_of else None,
                "applied":bool(i.physical_factor_as_of<=now and 0<=now-i.physical_factor_as_of<=30*86400 and
                    _finite(i.physical_factor) and 0<float(i.physical_factor)<=1.5)},
            amber_intervals=price_rows,amber_horizon_end=max((b for _,b,_ in i.import_price_intervals),default=0.),external_authority=i.external_authority,
            learned_pv_source=i.learned_pv_source if i.learned_pv_valid else "",learned_pv_active=bool(adaptive_reduction>0),
            pv_adjustment=dict(raw_p50_kw=None if raw_current is None else round(float(raw_current),7),
                shade_enabled=bool(s.pv_shading_enabled),shade_factor=round(float(self._shade_factor(slot)),7),
                adaptive_enabled=bool(s.pv_adaptive_enabled),adaptive_reduction=round(adaptive_reduction,7),
                adaptive_qualified=bool(adaptive_reduction>0),
                adaptive_qualification=("qualified" if adaptive_reduction>0 else
                    ("qualified zero correction" if i.learned_pv_valid and i.learned_pv_reduction==0 else i.learned_pv_qualification)),
                adaptive_state_as_of=iso(i.learned_pv_as_of) if i.learned_pv_valid else None,
                adaptive_consecutive_points=i.learned_pv_consecutive_points,
                adaptive_as_of=iso(i.learned_pv_as_of) if adaptive_reduction>0 else None,
                adaptive_source=i.learned_pv_source if adaptive_reduction>0 else None,
                effective_pv_kw=round(float(rows[0]['pv_dc_kw']),7) if rows else None),
            ev_plan_status=ev_status,ev_session_started_at=iso(i.ev_session_started_at) if i.ev_session_started_at else "",
            ev_session_energy_start_kwh=i.ev_session_energy_start_kwh,ev_meter_energy_kwh=i.ev_meter_energy_kwh,
            ev_schedule={"status":"unavailable" if ev_schedule_issues else "complete",
                "issues":list(ev_schedule_issues),"overridden_occurrences":list(ev_schedule_overridden),
                "occurrences_in_covered_horizon":len(weekly_ev)},
            ev_notify_plan_expired=bool(i.ev_plan_committed and i.ev_plan_end<=now and not i.ev_plan_notification_sent),
            ac_observed_phase=i.ac_observed_phase,ac_cutoff_local=f"{s.ac_cutoff_hour:02d}:{s.ac_cutoff_minute:02d}",
            calibration_age_seconds=max(0.,now-i.physical_factor_as_of) if i.physical_factor_as_of else None)
        return dict(schema_version=self.schema_version,snapshot_id=f"forecast-{slot}",as_of=iso(slot),observed_at=iso(i.observed_at),
            external_authority=i.external_authority,measurements=m,slots=rows,forecast_metadata=metadata)

ForecastProvider=Forecast

def migrate_forecast_settings(source:Mapping, *, source_schema:int)->dict:
    """Create app-owned v1 settings from explicitly reviewed, generic values.

    The offline artifact contains no private legacy values. An HA host adapter
    must map user-owned schedules and learned observations before calling this.
    """
    if source_schema not in (0,1): raise ValueError("unsupported forecast settings schema")
    if not isinstance(source,Mapping): raise ValueError("settings object required")
    defaults=asdict(ForecastSettings())
    allowed=set(defaults)
    unknown=set(source)-allowed
    if unknown: raise ValueError("unmapped settings: "+", ".join(sorted(unknown)))
    out={**defaults,**dict(source)}
    settings=ForecastSettings(**{k:v for k,v in out.items() if k in allowed})
    return {"schema_version":1,"forecast":asdict(settings),"migration":{"source_generation":"legacy-v5","status":"needs_user_confirmation","mapped_settings":{}}}

