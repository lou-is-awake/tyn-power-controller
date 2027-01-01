"""Cold-import and fake-host integration acceptance for the clean package."""
import importlib
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent

class CleanPackage(unittest.TestCase):
    def test_cold_import_without_legacy_core(self):
        self.assertFalse((ROOT / 'plant.py').exists())
        self.assertFalse((ROOT / 'core').exists())
        code = """import importlib\nmods=('engine','forecaster','runtime_types','native_bridge','executor','bridge','host','migration','services','runtime','transport','dashboard','native')\nfor n in mods: importlib.import_module(n)\n"""
        with tempfile.TemporaryDirectory() as td:
            target = pathlib.Path(td) / 'pkg'
            target.mkdir()
            for path in ROOT.iterdir():
                if path.is_file() and path.suffix == '.py':
                    (target / path.name).write_bytes(path.read_bytes())
            self.assertFalse((target / 'plant.py').exists())
            self.assertFalse((target / 'core').exists())
            result = subprocess.run([sys.executable, '-c', code], cwd=target,
                                    env={'PYTHONPATH': str(target)}, text=True,
                                    capture_output=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)



    def test_clean_resolver_reaches_native_profile_mapping(self):
        from datetime import datetime, timezone
        from executor import Controller, DispatchSettings
        from runtime_types import Fake, Journal, Plant, Signal
        t0 = 1_800_000_000 // 300 * 300
        now = t0 + 15
        iso = lambda t: datetime.fromtimestamp(t, timezone.utc).isoformat()
        pv = [2, 0, 0, 2, 2, 0, 0]
        rows = [dict(start=iso(t0 + i * 300), duration_hours=5/60,
                     pv_dc_kw=v, load_ac_kw=.4, reserve_soc=.15)
                for i, v in enumerate(pv)]
        class Forecast:
            def snapshot(self, slot):
                prices = [dict(start=iso(t0+i*300), end=iso(t0+(i+1)*300),
                               import_aud_kwh=.30, export_aud_kwh=.10) for i in range(7)]
                return dict(as_of=iso(slot),
                    forecast_metadata=dict(pv_boundary='NET_AC',
                        pv_measurement_boundary='NET_AC', amber_intervals=prices),
                    measurements=dict(soc=.70, load_ac_kw=.4, pv_dc_kw=2), slots=rows)
        plant = Plant(now, .70, .10, .20, Signal(t0, .30, .10, issued=t0+10), spike=1.)
        settings = DispatchSettings(30, 16.8, 19.2, 12, 12, 10, .98, .98,
                                    .9934693878, 91.4, .01)
        controller = Controller(Fake(), Journal(':memory:'), lambda: now,
                                lambda: plant, Forecast(), settings)
        target, reason, _ = controller.resolve(plant, now, t0)
        self.assertEqual(reason, 'VALUE_EXPORT')
        self.assertEqual(target.mode, 'sell')
        self.assertEqual(target.export, 10)
        self.assertGreater(target.discharge, 0)
        self.assertEqual(controller.dev.log, [])

    def test_single_runtime_owner_lock(self):
        from native import fixture
        from runtime import stamp
        t = int(stamp('2026-12-04T12:00:00+11:00'))
        with tempfile.TemporaryDirectory() as td:
            path = str(pathlib.Path(td) / 'tyn.sqlite3')
            endpoint, app = fixture(t, path)
            try:
                with self.assertRaisesRegex(RuntimeError, 'runtime already owned'):
                    fixture(t, path)
            finally:
                app.stop()

    def test_settled_statistics_accept_event_timed_held_samples_without_dispatch_age(self):
        from native import fixture
        from test_native_qualification import BASE
        endpoint,app=fixture(BASE,synthetic_history=False)
        self.addCleanup(lambda:None if app.closed else app.stop())
        end=int(BASE//3600)*3600;start=end-3600
        app.peer.t=end
        app.j.db.execute('DELETE FROM telemetry')
        app.j.db.execute('DELETE FROM telemetry_quality')
        # No sample lands exactly on the hour boundary. Values are held from
        # their timestamps with 240s event gaps, matching settled aggregates
        # without granting any live-dispatch freshness.
        for t in range(start-60,end,240):
            app.j.db.execute('INSERT OR REPLACE INTO telemetry VALUES(?,?,?,?,?,?)',
                             (t,1.2,.2,600.,.7,0.))
            app.j.db.execute('INSERT OR REPLACE INTO telemetry_quality VALUES(?,?,?,?,?,?)',
                             (t,1,1,1,1,1))
        app.j.db.commit()
        hour=app.peer.stats('hour',start,end)
        self.assertAlmostEqual(hour['home_ex_ev'][0]['mean'],1.2,places=8)
        self.assertAlmostEqual(hour['ac'][0]['mean'],.2,places=8)
        five=app.peer.stats('5minute',end-300,end)
        self.assertAlmostEqual(five['pv'][0]['mean'],600.,places=8)
        self.assertAlmostEqual(five['soc'][0]['mean'],.7,places=8)

    def test_dispatch_cannot_arm_without_explicit_offline_settings(self):
        from native import fixture
        from runtime import stamp
        t = int(stamp('2026-12-04T12:00:00+11:00'))
        endpoint, app = fixture(t)
        try:
            self.assertFalse(app.ctrl.armed)
            with self.assertRaisesRegex(RuntimeError, 'not reconciled|dispatch settings'):
                app.ctrl.arm()
            self.assertEqual(app.ctrl.dev.log, [])
        finally:
            app.stop()

if __name__ == '__main__': unittest.main()
