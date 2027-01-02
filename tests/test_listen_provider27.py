"""Offline contract tests. No registry, Docker, test requests or API calls."""
from pathlib import Path
from copy import deepcopy
import json
import re
import runpy
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
LAB = ROOT / 'tools/qa/listen27'
GATES = runpy.run_path(str(LAB / 'receipt.py'))
IMAGE = GATES['IMAGE']
CHECKS = GATES['CHECKS']
SHA = 'd' * 40
ACCEPT = {'passed': True, 'boot':'ready', 'checks': list(CHECKS), 'status': 204}


class PrivateLibrary(unittest.TestCase):
    def test_gated_workflow(self):
        workflow = (ROOT / '.github/workflows/ming-27-listen-library.yml').read_text()
        self.assertIn('branches: [codex/ming-os-27-release]', workflow)
        self.assertIn("paths: ['tools/qa/listen27/library-request']", workflow)
        self.assertIn("github.repository == 'bzm2008/ming-os'", workflow)
        self.assertIn('persist-credentials: false', workflow)
        self.assertEqual(workflow.count('  contents: read'), 1)
        self.assertEqual(workflow.count('      - uses:') + workflow.count('        uses:'), 3)
        self.assertEqual(len(re.findall(r'uses: actions/[-a-z]+@[0-9a-f]{40}\b', workflow)), 3)
        self.assertEqual(re.findall(r'^          path: (.*)$', workflow, re.M),
                         ['${{ runner.temp }}/listen27-validated/receipt.json'])
        for blocked in ('pull_request', 'workflow_dispatch', 'secrets.', 'github.token', 'write-all', 'self-hosted'):
            self.assertNotIn(blocked, workflow)

    def test_environment_and_transport(self):
        script = (LAB / 'run.sh').read_text()
        driver = (LAB / 'verify.cjs').read_text()
        self.assertIn("image='" + IMAGE + "'", script)
        self.assertRegex(IMAGE, r'^docker\.io/jellyfin/jellyfin@sha256:[a-f0-9]{64}$')
        for required in ('--network=none', '--network="container:$server"', '--log-driver=none',
                         '--read-only', '--cap-drop=ALL', '--pull=never', '--user=10001:10001',
                         '--security-opt=no-new-privileges', 'RUNNER_ENVIRONMENT', 'github-hosted'):
            self.assertIn(required, script)
        for blocked in ('--network=host', '--publish', '--mount', '--privileged', 'docker logs', 'docker.sock',
                        'NODE_TLS_REJECT_UNAUTHORIZED', 'rejectUnauthorized:false',
                        'process.env.', 'console.', '0.0.0.0', 'https://music.163.com'):
            self.assertNotIn(blocked, script + driver)
        self.assertNotRegex(script[script.index("common=("):], r'\s-[pPvV]\s')
        self.assertCountEqual(re.findall(r"pass\('([a-z0-9.-]+)'", driver), list(CHECKS))
        for path in ('/QuickConnect/Authorize?code=', '/Devices?id=', 'jellyfin.cjs', 'intent.mjs',
                     'await provider.stream(', 'state.itemsStatus===401', 'response.status===206',
                     'Buffer.from(await response.arrayBuffer()).equals('):
            self.assertIn(path, driver)
        self.assertNotIn('synthetic.cjs', driver)
        self.assertEqual(driver.count('process.stdout.write('), 1)

    def test_startup_capacity_and_diagnostics(self):
        script = (LAB / 'run.sh').read_text().split('docker inspect "$server" |')[0]
        for path in ['/config', '/cache']:
            self.assertIn('--tmpfs ' + path + ':rw,nosuid,nodev,noexec,size=3072m,uid=10001,gid=10001', script)
        preflight = (LAB / 'server-start.sh').read_text()
        self.assertIn('for p in /config /config/data /cache; do', preflight)
        self.assertIn('df -Pk', preflight)
        self.assertIn('-ge 2097152', preflight)
        self.assertIn('exec /jellyfin/jellyfin', preflight)
        self.assertIn('running-no-listener', script)
        self.assertIn('insufficient-capacity', script)
        failed = dict(passed=False, checks=['loopback-only'], status=0, boot='connection-refused')
        self.assertEqual(GATES['receipt'](failed, IMAGE, SHA)['startup'], 'connection-refused')
        for invalid in [dict(failed, boot='ready'),dict(failed, boot='private'),dict(ACCEPT, boot='pending')]:
            with self.assertRaises(ValueError):
                GATES['receipt'](invalid, IMAGE, SHA)

    def test_accepts_only_exact_success(self):
        safe = GATES['receipt'](ACCEPT, IMAGE, SHA)
        self.assertEqual(safe['completed'], list(CHECKS))
        self.assertIsNone(safe['failed_at'])
        self.assertFalse(safe['electron_ui'])
        for raw in [dict(ACCEPT, passed=1), dict(ACCEPT, status=401), dict(ACCEPT, checks=[]),
                    dict(ACCEPT, checks=True), dict(ACCEPT, http='extra'), dict(ACCEPT, passed=False),
                    dict(ACCEPT, checks=list(CHECKS)+['extra']), dict(ACCEPT, checks=list(reversed(CHECKS)))]:
            with self.assertRaises(ValueError):
                GATES['receipt'](raw, IMAGE, SHA)
        for pin, sha in [(IMAGE + ':latest', SHA), (IMAGE, 'refs/heads/main')]:
            with self.assertRaises(ValueError):
                GATES['receipt'](ACCEPT, pin, sha)

    def test_failure_is_safe_and_not_success(self):
        raw = {'passed': False, 'boot':'ready', 'checks': list(CHECKS[:CHECKS.index('range-206')]), 'status': 403}
        with tempfile.TemporaryDirectory() as tmp:
            cmd = [sys.executable, '-IB', str(LAB / 'receipt.py'), 'accept', IMAGE, SHA, tmp]
            path = Path(tmp) / 'listen27-validated/receipt.json'
            for invalid in [json.dumps(dict(raw, data='private')), 'private', 'private' * 10000]:
                failure = subprocess.run(cmd, universal_newlines=True, input=invalid,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                self.assertNotEqual(failure.returncode, 0)
                self.assertFalse(path.exists())
                self.assertNotIn('private', failure.stdout + failure.stderr)
            failure = subprocess.run(cmd, universal_newlines=True, input=json.dumps(raw),
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertNotEqual(failure.returncode, 0)
            safe = json.loads(path.read_text())
            self.assertFalse(safe['passed'])
            self.assertEqual(safe['failed_at'], 'range-206')
            self.assertNotIn('range-206', safe['completed'])

    def test_docker_isolation_fails_closed(self):
        host = dict(NetworkMode='none', ReadonlyRootfs=True, Privileged=False, CapDrop=['ALL'],
                    Binds=None, PortBindings={}, PublishAllPorts=False, LogConfig={'Type': 'none'},
                    Tmpfs={path: 'rw' for path in ['/config', '/tmp', '/tones', '/cache']})
        base = dict(HostConfig=host, Config={'User':'10001:10001'}, State={'Running':True},
                    Mounts=[], NetworkSettings={'Ports':{'8096/tcp':None}})
        GATES['inspect']([base])
        for change in [dict(NetworkMode='host'),dict(NetworkMode='bridge'), dict(Privileged=True),
                       dict(CapDrop=[]),dict(Binds=['/tmp:/media']),dict(PortBindings={'8096/tcp':[{}]}),
                       dict(LogConfig={'Type':'json-file'}),dict(Tmpfs={}),dict(Devices=['device'])]:
            copy = deepcopy(base)
            copy['HostConfig'].update(change)
            with self.assertRaises(ValueError):
                GATES['inspect']([copy])
        for change in [dict(Mounts=[dict(Type='bind')]),dict(Config={'User':'0'}),
                       dict(NetworkSettings={'Ports':{'8096/tcp':[{}]}})]:
            with self.assertRaises(ValueError):
                GATES['inspect']([dict(base, **change)])


if __name__ == '__main__':
    unittest.main()
