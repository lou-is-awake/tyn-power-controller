from native import *
from runtime import example_inputs,dt
from datetime import timedelta
import unittest,tempfile

T=int(stamp('2026-12-04T12:00:00+11:00'))

class Native(unittest.TestCase):
    def setup_pair(self,ev_meter=False):
        e,a=fixture(T,ev_meter=ev_meter)
        self.addCleanup(a.stop)
        return e,a
    def drive(self,e,a):
        with self.assertRaises(EOFError):a.peer.run(a,lambda:e.t)
    def test_only_native(self):
        e,a=self.setup_pair()
        e.frames=[(T+15,None,None)]
        self.drive(e,a)
        self.assertEqual(e.subscriptions,1)
        self.assertEqual(a.peer.listeners,0)
        self.assertEqual(a.ctrl.dev.log,[])
        self.assertIsNone(a.peer.core.gateway)
        self.assertEqual(set(x.split('/')[-1] for m,x in e.calls if m=='GET'),set(a.peer.ids.values()))
        self.assertNotIn('energy',a.peer.ids)
        self.assertNotIn('home_ex_ev',a.peer.ids)
        with self.assertRaises(PermissionError):a.peer.core._request('POST','/services/number/set_value',{'entity_id':a.peer.ids['backup'],'value':1})
        with self.assertRaises(ValueError):mapping(dict(a.peer.ids,voltage='input_number.value'))
        self.drive(e,a)
        self.assertEqual(e.subscriptions,2)
        self.assertFalse(a.ctrl.armed)
    def test_from_native_ev(self):
        e,a=self.setup_pair(ev_meter=True)
        load=a.peer.ids['load']
        e.states[load]['state']='7000'
        e.states[a.peer.ids['ev_power']]=dict(row(T,6693,'W'),entity_id=a.peer.ids['ev_power'])
        e.states[a.peer.ids['ev_energy']]=dict(row(T,100,'kWh'),entity_id=a.peer.ids['ev_energy'])
        e.frames=[(T+x,None,None) for x in range(15,75,15)]
        total=100+6.693*60/3600
        e.frames.append((T+75,a.peer.ids['ev_energy'],dict(row(T+75,total,'kWh'),entity_id=a.peer.ids['ev_energy'])))
        e.frames.extend((T+x,None,None) for x in range(90,106,15))
        self.drive(e,a)
        h,p=a.j.db.execute('SELECT home,ev FROM telemetry WHERE t=?',(T+75,)).fetchone()
        self.assertAlmostEqual(p,6.693)
        self.assertAlmostEqual(h,.307)
        self.assertAlmostEqual(a.d['energy'],6.693*60/3600,8)
    def test_raw_stats(self):
        e,a=self.setup_pair()
        for x in range(15,316,15):
            if x%60==0:
                for k in ('soc','load','pv','ac','power_now'):
                    key=a.peer.ids[k]
                    r=dict(e.states[key],last_reported=iso(T+x),last_updated=iso(T+x))
                    if k=='pv':r['state']='1800'
                    e.frames.append((T+x,key,r))
            else:e.frames.append((T+x,None,None))
        self.drive(e,a)
        v=a.peer.stats('5minute',T,T+300)['pv'][0]
        self.assertEqual((v['min'],v['max'],v['mean']),(1200,1800,1680))
        a.peer.gap(T+120)
        with self.assertRaises(ValueError):a.peer.stats('5minute',T,T+300)
    def test_week(self):
        e,a=self.setup_pair()
        end=int(dt(T).replace(hour=0).timestamp())
        start=end-7*86400
        a.j.db.executemany('INSERT INTO telemetry VALUES(?,?,?,?,?,?)',
            ((x,.512+dt(x).hour/1000,.212,1000,60,0) for x in range(start,end,15)))
        a.profile(T)
        self.assertEqual(a.source.inputs.load_profile_kw,tuple((312+n)/1000 for n in range(24)))
        self.assertEqual(a.local.l['profile_window_end'],end)
        a.peer.gap(start+15)
        with self.assertRaises(ValueError):a.peer.stats('hour',start,end)
    def test_no_seed_no_fabrication(self):
        e,a=self.setup_pair()
        _,policy,i,seed=example_inputs(T)
        b=offline_host(T,dict(native=a.peer.ids,archived=seed),policy,i,':memory:',e)
        self.addCleanup(b.stop)
        self.drive(e,b)
        self.assertEqual(b.source.inputs.load_profile_complete_days,0)
        self.assertIn('profile',b.errors)
    def test_persistence(self):
        e,a=self.setup_pair()
        _,policy,i,seed=example_inputs(T)
        seed.update(profile_kw=[.65]*24,profile_window_end=T-43200,profile_as_of=T-28800)
        with tempfile.TemporaryDirectory() as tmp:
            settings=dict(native=a.peer.ids,archived=seed)
            b=offline_host(T,settings,policy,i,tmp+'/record',e)
            self.drive(e,b)
            b.stop()
            seed['profile_kw']=[.1]*24
            c=offline_host(T+15,settings,policy,i,tmp+'/record',e)
            self.assertEqual(c.source.inputs.load_profile_kw,(.65,)*24)
            self.assertEqual(c.source.inputs.load_profile_as_of,T-28800)
            c.stop()
    def test_missing(self):
        e,a=self.setup_pair()
        e.frames=[(T+15,a.peer.ids['ac'],None),(T+30,None,None)]
        self.drive(e,a)
        self.assertNotIn('sample',a.errors)
        self.assertAlmostEqual(a.j.db.execute('SELECT home FROM telemetry WHERE t=?',(T+15,)).fetchone()[0],1.2)
        self.assertEqual(a.j.db.execute('SELECT home,ac FROM telemetry_quality WHERE t=?',(T+15,)).fetchone(),(1,0))

    def test_ev_meter_observation_is_independent_of_battery_soc(self):
        e,a=self.setup_pair(ev_meter=True)
        self.drive(e,a)
        at=a.peer.t
        a.source.cache['ev_power']=row(at,6.0,'kW')
        a.source.cache['ev_energy']=row(at,20.0,'kWh')
        a.source.cache['soc']={}
        before=a.source.inputs
        a.peer._native_ev_observation(a,a.source.cache)
        self.assertIsNot(a.source.inputs,before)
        self.assertTrue(a.source.inputs.ev_active)
        self.assertFalse(a.ctrl.armed)
        self.assertEqual(a.ctrl.dev.log,[])
    def test_endpoint_gate(self):
        with self.assertRaises(PermissionError):offline_host(T,{},None,None,':memory:',object())
