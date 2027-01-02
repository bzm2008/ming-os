#!/usr/bin/python3
"""Package-only fingerprint regression in a disposable, offline container.

Upstream fprintd test infrastructure supplies a private bus and mock PolicyKit
and logind. All scans are short arbitrary strings for libfprint virtual_device.
No fingerprint images are extracted or read.
"""
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time
import unittest

PROOF = Path('/proof')
SOURCE = Path('/opt/fprintd-fixture')
QA_USER = 'ming-fprint-fixture'
MATCH = 'ming-test-template-alpha'
MISMATCH = 'ming-test-template-beta'
FIXTURE_PASSWORD = 'fixture-only-2702'  # Only the synthetic image account.

sys.path.insert(0, str(SOURCE / 'tests'))
import fprintd as upstream


class Report(unittest.TextTestResult):
    """Emit an individual outcome even when an upstream fixture skips a test."""
    def __init__(self, stream, descriptions, verbosity):
        super().__init__(stream, descriptions, verbosity)
        self.outcomes = {}

    def addSuccess(self, test):
        super().addSuccess(test)
        self.outcomes[test.id()] = 'pass'

    def addError(self, test, err):
        super().addError(test, err)
        self.outcomes[test.id()] = 'error'

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self.outcomes[test.id()] = 'fail'

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        self.outcomes[test.id()] = f'skip: {reason}'


def guard():
    status = Path('/proc/self/status').read_text()
    if not re.search(r'^CapEff:\s+0+$', status, re.M):
        raise RuntimeError('effective capabilities must be empty')
    if not re.search(r'^NoNewPrivs:\s+1$', status, re.M):
        raise RuntimeError('no-new-privileges is required')
    if {p.name for p in Path('/sys/class/net').iterdir()} - {'lo'}:
        raise RuntimeError('unexpected network interface')
    if Path('/dev/bus/usb').exists() or list(Path('/dev').glob('hidraw*')):
        raise RuntimeError('real USB or fingerprint hardware is prohibited')
    if not Path('/.dockerenv').exists():
        raise RuntimeError('disposable Docker container required')
    if os.environ.get('DBUS_SYSTEM_BUS_ADDRESS') or os.environ.get('DBUS_SESSION_BUS_ADDRESS'):
        raise RuntimeError('inherited bus address prohibited')
    if list((SOURCE / 'tests').rglob('*.png')):
        raise RuntimeError('fingerprint images are prohibited')


def run_pam(confdir, method, secret='', remote=False, background=False):
    p = subprocess.Popen(['/opt/lab/pam-probe', str(confdir), method,
                          'remote' if remote else 'local'],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, universal_newlines=True)
    p.stdin.write(secret + '\n')
    p.stdin.close()
    # communicate() may try to flush stdin even though the only input is sent.
    p.stdin = None
    return p if background else pam_result(p)


def pam_result(p):
    try:
        output, err = p.communicate(timeout=18)
    except subprocess.TimeoutExpired:
        p.kill()
        p.communicate()
        raise
    if p.returncode or not re.fullmatch(r'authenticate=\d+ account=-?\d+\n', output):
        raise AssertionError(f'PAM probe failed (exit={p.returncode}): {output!r} {err!r}')
    return tuple(map(int, re.findall(r'-?\d+', output)))


class PamMethods:
    def configure_pam(self):
        folder = tempfile.TemporaryDirectory(dir=self.test_dir)
        self.addCleanup(folder.cleanup)
        self.confdir = Path(folder.name)
        (self.confdir / 'fingerprint').write_text(
            'auth requisite pam_fprintd.so max-tries=1 timeout=10\n'
            'account required pam_unix.so\n')
        (self.confdir / 'password').write_text(
            'auth required pam_unix.so\naccount required pam_unix.so\n')

    def password_fallback(self):
        self.assertEqual(run_pam(self.confdir, 'password', FIXTURE_PASSWORD), (0, 0))
        self.assertNotEqual(run_pam(self.confdir, 'password', 'fixture-incorrect')[0], 0)
        self.assertNotEqual(run_pam(self.confdir, 'password')[0], 0)


class NoDevice(PamMethods, upstream.FPrintdTest):
    # Retain the upstream private bus and default-deny polkit fixture but do
    # not create a virtual device and do not exclude drivers in this test.
    socket_env = 'MING_QA_UNUSED_SOCKET'
    device_driver = 'no_device_expected'

    def test_actual_no_device_and_password_fallback(self):
        os.environ.pop('FP_DRIVERS_ALLOWLIST', None)
        os.environ.pop('FP_DRIVERS_WHITELIST', None)
        self.daemon = None
        self.manager = None
        self.device = None
        self.daemon_start()
        self.assertEqual(self.manager.GetDevices(), [])
        with self.assertFprintError('NoSuchDevice'):
            self.manager.GetDefaultDevice()
        self.configure_pam()
        self.assertEqual(run_pam(self.confdir, 'fingerprint')[0], 9)  # PAM_AUTHINFO_UNAVAIL
        self.password_fallback()


class VirtualDevice(PamMethods, upstream.FPrintdVirtualNoStorageDeviceBaseTest):
    def setUp(self):
        super().setUp()
        self.configure_pam()

    def wait_for_scan(self, process):
        until = time.monotonic() + 8
        while time.monotonic() < until:
            while upstream.ctx.pending():
                upstream.ctx.iteration(False)
            if self.finger_needed:
                return
            if process.poll() is not None:
                self.fail('PAM finished before requesting a fingerprint')
            time.sleep(0.025)
        self.fail('PAM never requested virtual fingerprint')

    def start_pam(self):
        p = run_pam(self.confdir, 'fingerprint', background=True)
        def stop():
            if p.poll() is None:
                p.kill()
                p.wait(timeout=2)
        self.addCleanup(stop)
        return p

    def enroll_for_pam(self):
        self.enroll_image(MATCH, claim_user=QA_USER)
        self.assertEqual(self.device.ListEnrolledFingers('(s)', QA_USER), ['right-index-finger'])

    def test_enrollment_deletion_permissions_and_local_state(self):
        # Empty username is the bus caller. No cross-user permission needed.
        self._polkitd_obj.SetAllowed([upstream.FprintDevicePermission.enroll,
                                      upstream.FprintDevicePermission.verify])
        self.device.Claim('(s)', '')
        self.addCleanup(self.try_release)
        self.enroll_image(MATCH)
        self.assertEqual(self.device.ListEnrolledFingers('(s)', ''), ['right-index-finger'])
        files = list(Path(self.state_dir).rglob('*'))
        templates = [p for p in files if p.is_file()]
        self.assertEqual(len(templates), 1)
        self.assertGreater(templates[0].stat().st_size, 0)
        for folder in (p for p in files if p.is_dir()):
            self.assertEqual(stat.S_IMODE(folder.stat().st_mode) & 0o077, 0)
        self.assertEqual(stat.S_IMODE(Path(self.state_dir).stat().st_mode) & 0o077, 0)
        with self.assertFprintError('PermissionDenied'):
            self.device.ListEnrolledFingers('(s)', QA_USER)
        self._polkitd_obj.SetAllowed([upstream.FprintDevicePermission.verify])
        with self.assertFprintError('PermissionDenied'):
            self.device.DeleteEnrolledFingers2()
        self._polkitd_obj.SetAllowed([upstream.FprintDevicePermission.enroll])
        self.device.DeleteEnrolledFingers2()
        self.device.Release()
        self._polkitd_obj.SetAllowed([upstream.FprintDevicePermission.verify])
        with self.assertFprintError('NoEnrolledPrints'):
            self.device.ListEnrolledFingers('(s)', '')
        self.assertFalse(templates[0].exists())

    def test_actual_pam_match(self):
        self.enroll_for_pam()
        p = self.start_pam()
        self.wait_for_scan(p)
        self.send_image(MATCH)
        self.assertEqual(pam_result(p), (0, 0))

    def test_actual_pam_max_tries_and_password_fallback(self):
        self.enroll_for_pam()
        p = self.start_pam()
        self.wait_for_scan(p)
        self.send_image(MISMATCH)
        self.assertEqual(pam_result(p), (11, -1))  # PAM_MAXTRIES after one mismatch.
        self.password_fallback()

    def test_actual_pam_no_enrollment_and_remote_rejected(self):
        self.assertEqual(run_pam(self.confdir, 'fingerprint')[0], 9)
        self.enroll_for_pam()
        self.assertEqual(run_pam(self.confdir, 'fingerprint', remote=True)[0], 9)

    def test_actual_pam_timeout(self):
        self.enroll_for_pam()
        p = self.start_pam()
        self.wait_for_scan(p)
        start = time.monotonic()
        self.assertEqual(pam_result(p)[0], 9)
        self.assertGreaterEqual(time.monotonic() - start, 7)

    def test_actual_pam_device_removed(self):
        self.enroll_for_pam()
        p = self.start_pam()
        self.wait_for_scan(p)
        self.send_remove()
        self.assertNotEqual(pam_result(p)[0], 0)
        self.password_fallback()

    def test_enroll_cancel(self):
        self.device.Claim('(s)', QA_USER)
        self.addCleanup(self.try_release)
        self.device.EnrollStart('(s)', 'right-index-finger')
        self.device.EnrollStop()
        self.wait_for_result(expected='enroll-failed')
        with self.assertFprintError('NoEnrolledPrints'):
            self.device.ListEnrolledFingers('(s)', QA_USER)


def check_packaged_policy():
    service = Path('/usr/lib/systemd/system/fprintd.service').read_text()
    profile = Path('/usr/share/pam-configs/fprintd').read_text()
    assert 'StateDirectory=fprint' in service and 'StateDirectoryMode=0700' in service
    assert 'ProtectHome=true' in service and 'NoNewPrivileges=true' in service
    assert 'Default: no' in profile and 'max-tries=1 timeout=10' in profile
    return True


def run_upstream_mock_pam():
    """Independent fallback for missing packaged virtual driver; no real daemon."""
    module = next(Path('/usr/lib').glob('*/security/pam_fprintd.so'))
    wrapper = next(Path('/usr/lib').glob('*/libpam_wrapper.so'))
    work = PROOF / 'mock-work'; work.mkdir()
    (work / 'tests/pam').mkdir(parents=True)
    with tempfile.TemporaryDirectory() as services:
        Path(services, 'fprintd-pam-test').write_text(f'auth required {module} debug timeout=10\n')
        env = {k: v for k, v in os.environ.items() if not k.startswith(('FP_', 'DBUS_'))}
        env.update(TOPSRCDIR=str(SOURCE), TOPBUILDDIR=str(work),
                   LD_PRELOAD=str(wrapper), PAM_WRAPPER='1', PAM_WRAPPER_DEBUGLEVEL='0',
                   PAM_WRAPPER_SERVICE_DIR=services)
        tests = ('test_pam_no_device', 'test_pam_fprintd_identify_error2',
                 'test_pam_fprintd_auth', 'test_pam_fprintd_no_fingers',
                 'test_pam_fprintd_failed_auth', 'test_pam_notices_fprintd_disappearing')
        args = [sys.executable, str(SOURCE / 'tests/pam/test_pam_fprintd.py')]
        args.extend('TestPamFprintd.' + test for test in tests)
        with (PROOF / 'mock-pam.log').open('w') as log:
            completed = subprocess.run(args, env=env, stdout=log, stderr=subprocess.STDOUT,
                                       timeout=80, check=False)
        return completed.returncode == 0


def main():
    report = {'scope': 'Debian 13 packaged fprintd + PAM, virtual string scans',
              'physical_sensor_tested': False, 'production_polkit_tested': False,
              'product_login_lock_ui_tested': False, 'verified': False}
    path = PROOF / 'fingerprint.json'
    try:
        guard()
        report['isolation_guard'] = True
        report['packaged_policy'] = check_packaged_policy()
        classes = (NoDevice, VirtualDevice)
        suite = unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromTestCase(cls) for cls in classes)
        # Upstream prints use identifiers only with virtual_device. No image fixtures exist.
        runner = unittest.TextTestRunner(verbosity=2, resultclass=Report)
        result = runner.run(suite)
        report['tests'] = result.outcomes
        report['real_virtual_driver'] = any(name.startswith('__main__.VirtualDevice.') and outcome == 'pass'
                                            for name, outcome in result.outcomes.items())
        report['verified'] = result.wasSuccessful() and not result.skipped and result.testsRun == 8
        if not report['real_virtual_driver']:
            report['upstream_mock_pam_only'] = run_upstream_mock_pam()
        return 0 if report['verified'] else 1
    finally:
        path.write_text(json.dumps(report, indent=2) + '\n')


if __name__ == '__main__':
    sys.exit(main())
