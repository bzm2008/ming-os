"""Synthetic serial / media fixtures for the diskless OVMF measurement."""
import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('uefi_probe', ROOT / 'tools/qa/secure-boot27/measure.py')
probe = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(probe)
DENIAL = 'BdsDxe: failed to load Boot0001 "UEFI QEMU DVD-ROM QM00001" from PciRoot(0x0)/Sata(0x0): Access Denied'
LOG = '[0] secureboot: Secure boot enabled\n[0] Kernel is locked down from EFI Secure Boot mode'


class SecureBootMeasurement(unittest.TestCase):
    def test_rejection_needs_attributed_firmware_denial(self):
        for message in (DENIAL, DENIAL.replace('Access Denied', 'Security Violation')):
            self.assertEqual(probe.classify(probe.evidence(message), False, False), 'firmware-rejected')
        for message in ('', 'permission denied', DENIAL.replace('DVD-ROM', 'PXE'),
                        DENIAL.replace('Access Denied', 'Not Found'), DENIAL.replace('BdsDxe', 'grub')):
            self.assertEqual(probe.classify(probe.evidence(message), False, False), 'inconclusive')
        for message in ('Linux version 6.12', LOG):
            self.assertEqual(probe.classify(probe.evidence(DENIAL + '\n' + message), False, False),
                             'conflicting-evidence')

    def test_visual_or_pe_evidence_alone_cannot_pass(self):
        for log in ('', 'SecureBootEnable: 1', *LOG.splitlines()):
            self.assertNotEqual(probe.classify(probe.evidence(log), True, True), 'secure-live')
        self.assertNotEqual(probe.classify(probe.evidence(LOG), False, True), 'secure-live')
        self.assertNotEqual(probe.classify(probe.evidence(LOG), True, False), 'secure-live')
        self.assertEqual(probe.classify(probe.evidence(LOG), True, True), 'secure-live')

    def test_require_both_ms_databases_and_enabled_state(self):
        certs = dict(PK=['platform'], KEK=['Microsoft Corporation KEK CA 2011'],
                     db=['Microsoft Corporation UEFI CA 2011'])
        state = dict(certificates=certs, SecureBootEnable='01', unexpected_overrides=[])
        probe.check_enrollment(state)
        for change in [dict(SecureBootEnable='00'), dict(SecureBootEnable=None),
                       dict(unexpected_overrides=['MokSBState'])] + [
                           dict(certificates=dict(certs, **{key: ['other'] if key != 'PK' else []}))
                           for key in certs]:
            with self.assertRaises(ValueError):
                probe.check_enrollment(dict(state, **change))

    def test_optical_only(self):
        code = probe.OVMF / 'OVMF_CODE_4M.secboot.fd'
        args = probe.command('/media/a.iso', code, '/tmp/vars.fd', '/report/out.serial', '/tmp/monitor')
        self.assertIn('q35,accel=kvm,smm=on', args)
        self.assertIn('driver=cfi.pflash01,property=secure,value=on', args)
        self.assertEqual(args[args.index('-nic') + 1], 'none')
        self.assertEqual(args.count('-drive'), 3)
        self.assertFalse(set(args).intersection({'-kernel', '-initrd', '-append', '-hda', '-bios'}))
        self.assertIn('if=ide,media=cdrom,format=raw,readonly=on,file=/media/a.iso', args)
        params = ('/media/a.iso', code, '/tmp/vars.fd')
        iso = dict(inserted=dict(file=params[0], ro=True, drv='raw'))
        probe.verify_media([iso], *params)
        for bad in ([], [iso, iso], [dict(inserted=dict(iso['inserted'], ro=False))],
                    [iso, dict(inserted=dict(file='/tmp/data.fd', ro=False, drv='raw'))]):
            with self.assertRaises(ValueError):
                probe.verify_media(bad, *params)

    def test_pin_and_scope(self):
        pin = (ROOT / 'tools/qa/secure-boot27/request').read_text().split()
        self.assertEqual(len(pin), 4)
        self.assertRegex(pin[2], r'^[a-f0-9]{64}$')
        workflow = (ROOT / '.github/workflows/ming-27-secure-boot.yml').read_text()
        for expected in ('--network=none', '--read-only', '--cap-drop=ALL', ':/media:ro',
                         'persist-credentials: false', 'ming27-release-$sha', 'ming-27-iso.yml',
                         'timeout -k 10s 8m', 'if: always()'):
            self.assertIn(expected, workflow)
        self.assertNotIn('--privileged', workflow)


class DebianSignedControl(unittest.TestCase):
    def test_runtime_witness_requires_secure_user_mode_and_kernel_lockdown(self):
        spec = importlib.util.spec_from_file_location('control_probe', ROOT / 'tools/qa/secure-boot27/control.py')
        control = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(control)
        line = 'DEBIAN_CONTROL SecureBoot=1 SetupMode=0 lockdown=none [integrity] confidentiality\r\n'
        self.assertTrue(control.witness(line))
        self.assertTrue(control.witness(line.replace('[integrity] confidentiality', 'integrity [confidentiality]')))
        for bad in (line.replace('Boot=1', 'Boot=0'), line.replace('Mode=0', 'Mode=1'),
                    line.replace('none [integrity]', '[none] integrity'), 'example: ' + line, LOG, ''):
            self.assertFalse(control.witness(bad))
        self.assertEqual(control.EFI['grubx64.efi'], 'usr/lib/grub/x86_64-efi-signed/gcdx64.efi.signed')
        self.assertEqual(control.EFI['BOOTX64.EFI'], 'usr/lib/shim/shimx64.efi.signed')

    def test_no_candidate_or_signing_operations_in_control(self):
        lab = ROOT / 'tools/qa/secure-boot27'
        workflow = (ROOT / '.github/workflows/ming-27-secure-control.yml').read_text()
        content = workflow + ''.join((lab / f).read_text() for f in ('control-init', 'control-packages', 'control.py'))
        for forbidden in ('--privileged', 'gh run download', 'sbsign ', '--disable-shim-lock',
                          'grub-install ', 'mokutil ', 'efibootmgr ', 'dpkg -i', 'apt-key '):
            self.assertNotIn(forbidden, content)
        for required in ('--network=none', '--read-only', 'dpkg-deb -x', 'sbverify', 'debian-uefi-ca.der',
                         'candidate_tested=False', 'installed_system_tested=False', 'SetupMode', 'lockdown'):
            self.assertIn(required, content)

    def test_signed_efivarfs_module_is_bound_to_same_guest_kernel(self):
        lab = ROOT / 'tools/qa/secure-boot27'
        setup = (lab / 'control-packages').read_text()
        init = (lab / 'control-init').read_text()
        self.assertIn('CONFIG_EFIVAR_FS=m', setup)
        self.assertIn('modinfo -F signer', setup)
        self.assertIn('modinfo -F vermagic', setup)
        self.assertIn('members.append(module.name)', (lab / 'control.py').read_text())
        self.assertLess(init.index('insmod /efivarfs.ko'), init.index('mount -t efivarfs -o ro'))
        self.assertNotIn('insmod -f', init)
        self.assertNotIn('hexdump -v -s', init + setup)
        self.assertIn('????????01)', init)
        self.assertIn('????????00)', init)
