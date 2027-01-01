"""Verify the Dockerfile copy set can run without registry or container access."""
import pathlib,shlex,shutil,subprocess,sys,tempfile,unittest

ROOT=pathlib.Path(__file__).resolve().parent

class DockerStageTests(unittest.TestCase):
    def test_staged_copy_closure_imports_and_fake_startup(self):
        dockerfile=(ROOT/'Dockerfile').read_text()
        self.assertNotIn('EXPOSE ',dockerfile)
        copies=[]
        for line in dockerfile.splitlines():
            if line.startswith('COPY '):
                parts=shlex.split(line)
                copies.extend(parts[1:-1])
        runtime={'app_entry.py','ha_app.py','native.py','runtime.py','host.py','bridge.py',
                 'forecaster.py','executor.py','heartbeat.py','runtime_types.py','services.py',
                 'migration.py','native_bridge.py','engine.py','transport.py','dashboard.py','elevated.py','notifications.py','recorder_recovery.py'}
        self.assertTrue(runtime <= set(copies),f'missing runtime modules: {sorted(runtime-set(copies))}')
        with tempfile.TemporaryDirectory(prefix='tyn-docker-stage-') as td:
            stage=pathlib.Path(td)
            for name in copies:
                src=ROOT/name
                self.assertTrue(src.is_file(),f'Docker COPY source missing: {name}')
                shutil.copy2(src,stage/name)
            result=subprocess.run([sys.executable,'-B','app_entry.py','--fake'],cwd=stage,
                stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,timeout=20,
                env={'PATH':__import__('os').environ.get('PATH',''),'PYTHONDONTWRITEBYTECODE':'1'})
            self.assertEqual(result.returncode,0,result.stdout)
            self.assertIn('subscriptions 1',result.stdout)
            self.assertIn('reason SAFE_VERIFIED',result.stdout)

if __name__=='__main__': unittest.main()
