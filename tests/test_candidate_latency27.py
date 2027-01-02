"""Latency policy and safety boundaries; no connection to the user's display."""
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools/vm27'))
try:
    import candidate_latency as lab
    import candidate_latency_guest as guest
    import candidate_latency_verify as verifier
    import performance_beta2 as perf
finally:
    sys.path.pop(0)


class Timing(unittest.TestCase):
    @staticmethod
    def row(low, high):
        return [low, high, high + 4100, 1400, 5500, 8000]

    def test_upper_bound_is_strict_and_excludes_first(self):
        cold = self.row(3000, 125000)
        fast = self.row(43000, 49999)
        unresolved = self.row(41000, 50000)
        late = self.row(50000, 55000)
        # 48th of 50 warm hits defines the nearest-rank P95.
        rows = [cold] + [fast] * 48 + [unresolved, late]
        result = lab.stats(rows)
        self.assertEqual(result['cold_n'], 1)
        self.assertEqual(result['cold_bounds_ms'], [3, 125])
        self.assertTrue(result['warm_p95_by_target'])
        self.assertEqual(result['p95_ms'], 49.999)
        self.assertEqual(result['warm_seen_by_target'], 48)
        self.assertEqual(result['warm_unresolved_at_target'], 1)
        self.assertEqual(result['warm_last_miss_after_target'], 1)
        rows[1] = unresolved
        self.assertFalse(lab.stats(rows)['warm_p95_by_target'])
        self.assertEqual(lab.stats(rows)['p95_ms'], 50)

    def test_map_is_not_a_timing_substitute(self):
        rows = [self.row(6100, 59000)] * 51
        details = [[6200, 7200, 51800, 6, 3800]] * 51
        observations = lab.observations(rows, details)
        self.assertEqual(observations['warm_map_notify']['p95_ms'], 3.8)
        self.assertEqual(observations['warm_hit_read_p95_ms'], 51.8)
        self.assertEqual(lab.stats(rows)['warm_unresolved_at_target'], 50)
        self.assertFalse(lab.stats(rows)['warm_p95_by_target'])
        self.assertRaises(RuntimeError, lab.observations, rows, details[:-1])

    def test_missing_or_inverted_sample_fails(self):
        rows = [self.row(18000, 19000)] * 51
        for bad in (rows[1:], rows + rows[:1], rows[:-1] + [self.row(10, 10)],
                    rows[:-1] + [self.row(True, 12)], rows[:-1] + [self.row(7, 32000001)]):
            self.assertRaises(RuntimeError, lab.stats, bad)

    def test_same_color_threshold_and_calibration(self):
        proof = Image.new('RGB', guest.SIZE, 'white')
        proof.paste((0, 119, 97), (37, 63, 63, 93))  # 780 pixels exactly
        self.assertEqual(guest.count(proof), 780)
        self.assertRaises(RuntimeError, guest.choose_patch, proof)
        proof.putpixel((64, 79), (2, 121, 99))
        self.assertEqual(guest.count(proof), 781)
        x, y = guest.choose_patch(proof)
        patch = proof.crop((x, y, x+44, y+34))
        self.assertEqual(guest.patch_count(patch.tobytes('raw', 'BGRX')), 781)

    def test_transient_hit_rejected_by_full_read(self):
        p = guest.Probe.__new__(guest.Probe)
        p.patch, p.deadline = (334, 193), 10**20
        raw = Image.new('RGB', guest.PATCH, (0,119,97)).tobytes('raw','BGRX')
        p.capture = lambda *args: (100, 200, raw)
        p.read = lambda: (210, 220, Image.new('RGB', guest.SIZE, 'white'))
        with patch.object(guest.time,"monotonic_ns",return_value=100):
            self.assertRaises(RuntimeError, p.transition, 1, True)

    def test_verifier_rejects_self_declared_pass(self):
        with tempfile.TemporaryDirectory() as scratch:
            base = Path(scratch)
            sha, digest = 'c'*40, 'b'*64
            def write(name, obj):
                (base/name).write_text(json.dumps(obj))
            media = dict(firmware='bios', memory_mib=2048, network='none',
                         drives=[dict(name='disposable.qcow2', type='qcow2', readonly=False)])
            for phase in ('live', 'installed', 'performance'):
                write(phase+'-media.json', dict(media, phase=phase))
            build = dict(version='27.0.0-rc.3', source_commit=sha, iso_sha256=digest,
                         build_id='2700-rc3-'+sha[:12]+'-20261228T120000Z', profile='beta-candidate', release_eligible=True,
                         architecture='amd64')
            write('build.json', build)
            write('shutdown-events.json', [dict(event='SHUTDOWN', data=dict(guest=True, reason='guest-shutdown'))])
            rows = [self.row(6100, 59000)] * 51
            details = [[6200, 7200, 51800, 6, 3800]] * 51
            proof = Image.new('RGB', guest.SIZE, (0,119,97))
            proof.save(base/'candidate-first.png')
            Image.new('RGB', (226,163), 'white').save(base/'candidate-commit.png')
            polling = lab.observations(rows, details)
            polling['patch_in_first_proof'] = [*guest.choose_patch(proof), 44, 34]
            data = dict(build, schema=3, memory_mib=2048, passed=True, guest_stage='complete',
                        completed=51, first_shutdown=dict(guest_shutdown=True), committed_network=True,
                        candidate=lab.stats(rows), polling=polling, latency_verdict='unresolved',
                        diagnostics={})
            write('candidate-latency.json', data)
            self.assertEqual(verifier.verify(base, sha, digest, 2048)['verdict'], 'unresolved')
            for change in (dict(profile='vm-test'), dict(release_eligible=False),
                           dict(release_eligible=1), dict(version='27.0.0-rc.2'),
                           dict(architecture='arm64'), dict(build_id='2700-rc3-'+'a'*12+'-20261228T120000Z')):
                write('build.json', dict(build, **change))
                write('candidate-latency.json', dict(data, **change))
                self.assertRaises(RuntimeError, verifier.verify, base, sha, digest, 2048)
            write('build.json', build)
            write('candidate-latency.json', data)
            self.assertRaises(RuntimeError, verifier.verify, base, sha, digest, 4096)
            data['latency_verdict'] = 'pass'
            write('candidate-latency.json', data)
            self.assertRaises(RuntimeError, verifier.verify, base, sha, digest, 2048)
            data['candidate']['p95_ms'] = 12
            write('candidate-latency.json', data)
            self.assertRaises(RuntimeError, verifier.verify, base, sha, digest, 2048)

    def test_only_dedicated_probe_accepts_four_gib(self):
        with tempfile.TemporaryDirectory() as scratch:
            base = Path(scratch)
            vm = SimpleNamespace(out=base, firmware='bios', size=(1280, 800), flags=[], memory=4096,
                                 work=base, disk=base/'disposable.qcow2', performance_check='short',
                                 metrics=False, extended=False, observe_display=False, alive=Mock())
            vm.proc = SimpleNamespace(args=[
                'qemu-system-x86_64', '-machine', 'q35,accel=kvm', '-cpu', 'host', '-m', '4096',
                '-smp', '4', '-vga', 'std', '-display', 'none', '-nic', 'none', '-no-reboot',
                '-device', 'qemu-xhci', '-device', 'usb-tablet', '-qmp', f'unix:{base}/qmp,server=on,wait=off',
                '-drive', f'file={vm.disk},if=virtio,format=qcow2', '-serial', f'file:{base}/performance.serial',
                '-smbios', perf.DMI, '-boot', 'order=c'])
            media = dict(phase='performance', firmware='bios', memory_mib=4096, network='none',
                         drives=[dict(name='disposable.qcow2', type='qcow2', readonly=False)])
            for name in ('performance', 'live'):
                (base/f'{name}-media.json').write_text(json.dumps(dict(media, phase=name)))
            build = dict(version='27.0.0-rc.3', iso_sha256='a'*64, profile='beta-candidate',
                         release_eligible=True, architecture='amd64', source_commit='c'*40,
                         build_id='2700-rc3-'+'c'*12+'-20261228T120000Z')
            with patch.object(perf, 'identity', return_value=build), patch.dict(
                    os.environ, CI='true', MING_QA_CANDIDATE_MIB='4096', CANDIDATE_DIGEST='a'*64):
                self.assertRaises(RuntimeError, perf.check_vm, vm, 'performance')
                self.assertIs(build, perf.check_vm(vm, 'performance', candidate_latency=True))
                for field, bad in [('performance_check', 'hour'), ('firmware', 'uefi'), ('memory', 2048),
                                   ('extended', True), ('observe_display', True)]:
                    with patch.object(vm, field, bad):
                        self.assertRaises(RuntimeError, perf.check_vm, vm, 'performance', candidate_latency=True)
                with patch.dict(os.environ, CANDIDATE_DIGEST='b'*64):
                    self.assertRaises(RuntimeError, perf.check_vm, vm, 'performance', candidate_latency=True)
                vm.proc.args[vm.proc.args.index('-nic')+1] = 'user'
                self.assertRaises(RuntimeError, perf.check_vm, vm, 'performance', candidate_latency=True)


if __name__ == '__main__':
    unittest.main()
