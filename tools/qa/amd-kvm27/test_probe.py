"""Offline guards only. No CI media, QEMU or KVM device is opened."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import guest
import probe


def cpu(number, flags, vendor='AuthenticAMD', name='AMD EPYC 7763 64-Core Processor'):
    return (f'processor: {number}\nvendor_id: {vendor}\nmodel name: {name}\n'
            f'flags: {" ".join(sorted(flags))}\n\n')


def qmp(enabled=True):
    return '\n'.join(map(json.dumps, [{'QMP': {}}, {'return': {}, 'id': 'capabilities'},
        {'return': {'enabled': enabled, 'present': True}, 'id': 'accelerator'},
        {'return': {}, 'id': 'quit'}]))


class Checks(unittest.TestCase):
    def test_frozen_request_and_matching_candidate(self):
        line = ' '.join(probe.CANDIDATE)
        with tempfile.TemporaryDirectory() as tmp:
            request, candidate = Path(tmp) / 'request', Path(tmp) / 'candidate'
            request.write_text(line + '\n')
            candidate.write_text(line + ' full\n')
            proof = probe.request_identity(request, candidate)
            self.assertEqual(proof['source_commit'], probe.CANDIDATE[1])
            self.assertEqual(proof['iso_size'], int(probe.CANDIDATE[3]))
            candidate.write_text(line.replace(probe.CANDIDATE[1], '0' * 40) + '\n')
            with self.assertRaises(RuntimeError):
                probe.request_identity(request, candidate)
            candidate.write_text(line + '\n')
            request.write_text(line + ' full\n')
            with self.assertRaises(RuntimeError):
                probe.request_identity(request, candidate)

    def test_native_amd_host_only_and_every_reported_cpu(self):
        full = probe.HOST_REQUIRED | {'fma', 'f16c'}
        valid = probe.host_observation(cpu(0, full) + cpu(1, full))
        self.assertEqual(valid['status'], 'eligible')
        self.assertEqual(valid['runner_cpu_vendor'], 'AuthenticAMD')
        self.assertTrue(all(valid['model_native_flags'].values()))
        incomplete = probe.host_observation(cpu(0, full) + cpu(1, full - {'fma'}))
        self.assertEqual(incomplete['model_native_flags'], {'amd-fx': True, 'amd-piledriver': False})
        for text in (cpu(0, full, vendor='GenuineIntel'),
                     cpu(0, full) + cpu(1, full, vendor='GenuineIntel'),
                     cpu(0, full - {'sse4a'}), cpu(0, full, name='unknown hardware'), ''):
            with self.subTest(text=text):
                self.assertEqual(probe.host_observation(text)['status'], 'unavailable')

    def test_refused_feature_names_are_strictly_filtered(self):
        lines='host does not support CPUID.80000001H:ECX.osvw [bit 9]\nCPUID.7.0.ebx.private [bit 1]'
        # A numeric code may contain a register separated by a colon.
        self.assertEqual(probe.refused_extensions(lines),['osvw'])
        self.assertEqual(probe.refused_extensions('paths, machine names, osvw, arbitrary diagnostic'),[])

    def test_kvm_preflight_requires_accelerator_enabled(self):
        self.assertTrue(probe.qmp_accepted(qmp()))
        for text in (qmp(False), 'garbage', '[]', qmp() + '\n{"error":{}}'):
            self.assertFalse(probe.qmp_accepted(text))
        with patch.object(probe.subprocess, 'run', return_value=Mock(returncode=0, stdout=qmp())) as execute:
            self.assertTrue(probe.model_preflight('amd-fx'))
            args = execute.call_args.args[0]
            self.assertIn('q35,accel=kvm', args)
            self.assertIn('Opteron_G4-v1,svm=off,fma4=off,xop=off,enforce=on', args)
            self.assertIn('-S', args)
            self.assertNotIn('-drive', args)
            self.assertEqual(args[args.index('-nic') + 1], 'none')
            self.assertEqual(execute.call_args.kwargs['timeout'], 25)

    def test_profile_specs_keep_original_model_firmware_and_memory(self):
        self.assertEqual(probe.MODELS, {
            'amd-fx': ('Opteron_G4-v1,svm=off,fma4=off,xop=off', 'bios', 4096),
            'amd-piledriver': ('Opteron_G5-v1,svm=off,fma4=off,xop=off,tbm=off', 'uefi', 2048)})
        for profile in probe.MODELS:
            self.assertNotIn('xsaveopt', probe.model_argument(profile))

    def test_no_added_extensions_on_either_guest_cpu(self):
        required = sorted({'lm', 'xsave', 'sse2', 'pni', 'cx16', 'lahf_lm', 'nx', 'avx'})
        good = {'flags_per_vcpu': [required, required.copy()], 'xsave': True, 'xsaveopt': False}
        probe.validate_guest(good, {'avx': True, 'avx2': False})
        for flag in ('avx2', *probe.GUEST_ABSENT):
            with self.subTest(flag=flag), self.assertRaises(RuntimeError):
                probe.validate_guest(dict(good, flags_per_vcpu=[required, required + [flag]]),
                                     {'avx': True, 'avx2': False})
        with self.assertRaises(RuntimeError):
            probe.validate_guest(dict(good, flags_per_vcpu=[required]), {'avx': True})
        with self.assertRaises(RuntimeError):
            probe.validate_guest(dict(good, xsaveopt=True), {'avx': True})

    def test_guest_reports_only_the_flag_allowlist_per_core(self):
        rows = cpu(0, {'xsave', 'other'}) + cpu(1, {'xsave', 'xsaveopt'})
        self.assertEqual(guest.flags_per_cpu(rows, {'xsave', 'xsaveopt'}),
                         [['xsave'], ['xsave', 'xsaveopt']])
        with self.assertRaises(ValueError):
            guest.flags_per_cpu(cpu(0, {'xsave'}), {'xsave'})


if __name__ == '__main__':
    unittest.main()
