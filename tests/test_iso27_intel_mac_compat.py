"""No Apple hardware or privileged build required for the signed-image contracts."""
import hashlib
import importlib.util
from pathlib import Path
import os
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / 'tools/iso27'
HOOK = TOOLS / 'mac-spi-hook'
BOOT = TOOLS / 'mac-spi-init-top'
CHECK = TOOLS / 'mac-compat-check.py'
KERNEL = '6.12.122+deb13-amd64'
FIRMWARE = 'usr/lib/firmware/i915/kbl_dmc_ver1_04.bin'
MODULES = (
    'kernel/drivers/mfd/intel-lpss-pci.ko.xz',
    'kernel/drivers/spi/spi-pxa2xx-platform.ko.xz',
    'kernel/drivers/input/keyboard/applespi.ko.xz',
)
MODNAMES = ('intel_lpss_pci', 'spi_pxa2xx_platform', 'applespi')
BOOT_IN_IMAGE = 'scripts/init-top/ming-apple-spi'


def checker():
    spec = importlib.util.spec_from_file_location('mac_compat_check', CHECK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def listing(*, i915=False, firmware=False, kernel=KERNEL):
    files = ['usr/lib/modules/' + kernel + '/' + entry for entry in MODULES] + [BOOT_IN_IMAGE]
    if i915:
        files.append('usr/lib/modules/' + kernel + '/kernel/drivers/gpu/drm/i915/i915.ko.xz')
    if firmware:
        files.append(FIRMWARE)
    return '\n'.join(files) + '\n'


class IntelMacTests(unittest.TestCase):
    def test_signed_intel_firmware_is_mandatory_and_build_has_actual_initrd_proof(self):
        names = (TOOLS / 'packages').read_text().split()
        self.assertEqual(names.count('firmware-intel-graphics'), 1)
        for unwanted in ('broadcom-sta-dkms','dkms','facetimehd-dkms','apple-bce-dkms','mbpfan'):
            self.assertNotIn(unwanted, names)
        base = (TOOLS / 'base.sh').read_text()
        self.assertIn('signed-by=/usr/share/keyrings/debian-archive-keyring.gpg', base)
        self.assertIn('trixie main contrib non-free-firmware', base)
        self.assertNotIn('--allow-unauthenticated', base)
        configure = (TOOLS / 'configure').read_text()
        update = configure.index('update-initramfs -u -k all')
        for entry in ('iso27/mac-spi-hook /etc/initramfs-tools/hooks/ming-apple-spi',
                      'iso27/mac-spi-init-top /etc/initramfs-tools/scripts/init-top/ming-apple-spi'):
            self.assertLess(configure.index(entry), update)
        build = (TOOLS / 'build').read_text()
        verify = build.index('python3 -IB tools/iso27/mac-compat-check.py /target > /out/mac-compat-proof.json')
        self.assertLess(build.index('python3 -IB tools/iso27/initrd-check.py /target /disc/live/initrd.img'), verify)
        self.assertLess(verify, build.index('mksquashfs'))
        self.assertIn('cmp "/disc/live/$component" "/tmp/read-$component"', build)

    def _runtime(self, vendor, model, *, acpi=True, fail=''):
        with tempfile.TemporaryDirectory() as directory:
            sys = Path(directory) / 'sys'
            dmi = sys / 'class/dmi/id'
            dmi.mkdir(parents=True)
            if vendor is not None:
                (dmi/'sys_vendor').write_text(vendor+'\n')
            if model is not None:
                (dmi/'product_name').write_text(model+'\n')
            if acpi:
                (sys/'bus/acpi/devices/APP000D:00').mkdir(parents=True)
            log = Path(directory)/'loading'
            # Run the real shell logic with a disposable sysfs fixture. The
            # installed entry only ever calls load_apple_spi /sys; no test
            # operand or environment override is provided at boot.
            code = BOOT.read_text()
            entry = '\nload_apple_spi /sys\n'
            self.assertEqual(code.count(entry),1)
            fake = '''modprobe() {
                printf '%s\\n' "$*" >> "$LOAD_LOG"
                [ "$3" != "$FAIL_MODULE" ]
            }
            '''
            result = subprocess.run(['sh','-ec',fake+code.replace(entry,'\nload_apple_spi "$1"\n'), 'fixture',str(sys)],
                env=dict(os.environ,LOAD_LOG=str(log),FAIL_MODULE=fail), universal_newlines=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=2)
            return result, log.read_text().splitlines() if log.exists() else []

    def test_guarded_apple_spi_loads_in_order_on_supported_dmi_and_acpi(self):
        for model in ('MacBookPro13,1','MacBookPro13,2','MacBookPro13,3','MacBookPro14,1','MacBookPro14,2','MacBookPro14,3'):
            with self.subTest(model=model):
                result, loaded = self._runtime('Apple Inc.',model)
                self.assertEqual(result.returncode,0,result.stderr)
                self.assertEqual(loaded,['-q -b '+name for name in MODNAMES])

    def test_nonapple_unknown_t2_nonmatching_or_missing_acpi_do_no_loading(self):
        for vendor, model, acpi in (('Dell Inc.','MacBookPro14,1',True),('Apple Inc.','MacBookPro15,2',True),
            ('Apple Inc.','MacBookPro14,10',True),('Apple Inc.','MacBookPro14,1',False),
            (None,'MacBookPro14,1',True),('Apple Inc.',None,True),('QEMU','Standard PC',False),
            ('Apple-ish','MacBookPro14,1',True)):
            with self.subTest(vendor=vendor,model=model,acpi=acpi):
                result, loaded = self._runtime(vendor,model,acpi=acpi)
                self.assertEqual(result.returncode,0,result.stderr)
                self.assertEqual(loaded,[])

    def test_driver_error_stops_optional_early_loading_without_failing_boot(self):
        for index, fail in enumerate(MODNAMES):
            with self.subTest(fail=fail):
                result, loaded = self._runtime('Apple Inc.','MacBookPro14,1',fail=fail)
                self.assertEqual(result.returncode,0,result.stderr)
                self.assertEqual(loaded,['-q -b '+name for name in MODNAMES[:index+1]])
                self.assertIn('Ming OS: Apple SPI early module unavailable',result.stderr)
        self.assertNotIn('sleep ',BOOT.read_text())
        self.assertNotIn('force_load',HOOK.read_text())
        for script, prereq in ((HOOK,''),(BOOT,'udev blacklist')):
            self.assertEqual(subprocess.run(['sh','-n',str(script)],stdout=subprocess.PIPE, stderr=subprocess.PIPE).returncode,0)
            result=subprocess.run(['sh',str(script),'prereqs'],stdout=subprocess.PIPE, stderr=subprocess.PIPE,universal_newlines=True,timeout=2)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertEqual(result.stdout.strip(),prereq)

    def test_hook_only_copies_modules_and_reports_copy_failure(self):
        code = HOOK.read_text()
        source = '. /usr/share/initramfs-tools/hook-functions'
        self.assertEqual(code.count(source),1)
        # Avoid sourcing an initramfs helper on the host. Replace that dependency
        # with a controlled fixture and exercise the real hook body.
        stub = '''manual_add_modules() { printf '%s\\n' "$1"; [ "$1" != "$FAIL_MODULE" ]; }
        '''
        for failure in ('', 'spi_pxa2xx_platform'):
            result = subprocess.run(['sh','-ec',code.replace(source,stub)],
                env=dict(os.environ,FAIL_MODULE=failure),stdout=subprocess.PIPE, stderr=subprocess.PIPE,universal_newlines=True,timeout=2)
            self.assertEqual(result.returncode==0,not failure,result.stderr)
            expected = list(MODNAMES) if not failure else list(MODNAMES[:2])
            self.assertEqual(result.stdout.splitlines(),expected)

    def test_initrd_manifest_rejects_missing_wrong_version_duplicate_and_fake_module_paths(self):
        mod=checker()
        actual=listing(i915=True,firmware=True)
        report=mod.verify_listing(actual,KERNEL)
        self.assertEqual(report['modules'],list(MODULES))
        self.assertTrue(report['i915_in_initramfs'])
        self.assertTrue(report['kbl_dmc_in_initramfs'])
        # Either usr-merged or legacy lib/ path describes the same correct boot payload.
        self.assertEqual(mod.verify_listing(actual.replace('usr/lib/','lib/'),KERNEL)['modules'],list(MODULES))
        for bad in (actual.replace(MODULES[1], 'kernel/drivers/other/spi-pxa2xx-platform.ko.xz'),
                    actual.replace(KERNEL,'6.12-other'),actual.replace(BOOT_IN_IMAGE,'scripts/init-bottom/ming-apple-spi'),
                    actual+actual.splitlines()[0]+'\n', actual.replace(FIRMWARE,'wrong/i915/kbl_dmc_ver1_04.bin')):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(ValueError,'initramfs'):
                    mod.verify_listing(bad,KERNEL)
        # A driver which is only loaded after the live/installed root is up
        # can obtain firmware from the real root; no fake early claim.
        report=mod.verify_listing(listing(),KERNEL)
        self.assertFalse(report['i915_in_initramfs'])
        self.assertFalse(report['kbl_dmc_in_initramfs'])

    def _root(self, directory):
        root=Path(directory).resolve()
        (root/'boot').mkdir()
        (root/'boot'/('initrd.img-'+KERNEL)).write_bytes(b'fixture-initrd')
        (root/'initrd.img').symlink_to('boot/initrd.img-'+KERNEL)
        for path, source in (('etc/initramfs-tools/hooks/ming-apple-spi', HOOK), ('etc/initramfs-tools/scripts/init-top/ming-apple-spi', BOOT)):
            target=root/path;target.parent.mkdir(parents=True);target.write_bytes(source.read_bytes());target.chmod(0o755)
        dmc=root/FIRMWARE;dmc.parent.mkdir(parents=True);dmc.write_bytes(b'firmware-fixture')
        return root

    def test_root_audit_verifies_exact_package_payload_and_actual_lsinitramfs_not_source_only(self):
        mod=checker()
        for state in ('clean','wrong-owner','package-uninstalled','changed-firmware','missing-firmware',
                      'modified-runtime-script','non-executable-runtime-script','symlink-firmware','module-missing','i915-dmc-missing'):
            with self.subTest(state=state), tempfile.TemporaryDirectory() as directory:
                root=self._root(directory); calls=[]
                if state=='missing-firmware':(root/FIRMWARE).unlink()
                if state=='symlink-firmware':
                    (root/FIRMWARE).unlink();(root/FIRMWARE).symlink_to(root/'boot'/('initrd.img-'+KERNEL))
                runtime=root/'etc/initramfs-tools/scripts/init-top/ming-apple-spi'
                if state=='modified-runtime-script':runtime.write_text('changed')
                if state=='non-executable-runtime-script':runtime.chmod(0o644)
                def capture(args):
                    calls.append(tuple(args))
                    if '-W' in args:
                        return ('deinstall ok config-files' if state=='package-uninstalled' else 'install ok installed')+'\t20250410-2\t28978\n'
                    if '-S' in args:
                        return ('wrong-package' if state=='wrong-owner' else 'firmware-intel-graphics')+': /'+FIRMWARE+'\n'
                    if '--verify' in args:
                        return '??5?????? /'+FIRMWARE+'\n' if state=='changed-firmware' else ''
                    if args[0]=='/usr/bin/lsinitramfs':
                        value=listing(i915=True,firmware=state!='i915-dmc-missing')
                        return value.replace(MODULES[0],'missing.ko') if state=='module-missing' else value
                    raise AssertionError(args)
                if state=='clean':
                    receipt=mod.audit(root,capture)
                    self.assertEqual(receipt['firmware']['package'],'firmware-intel-graphics')
                    self.assertEqual(receipt['firmware']['version'],'20250410-2')
                    self.assertEqual(receipt['firmware']['installed_size_kib'],28978)
                    self.assertEqual(receipt['firmware']['bytes'],len(b'firmware-fixture'))
                    self.assertEqual(receipt['firmware']['sha256'],hashlib.sha256(b'firmware-fixture').hexdigest())
                    self.assertEqual(receipt['initramfs']['kernel'],KERNEL)
                    self.assertTrue(receipt['initramfs']['i915_in_initramfs'])
                    self.assertTrue(receipt['initramfs']['kbl_dmc_in_initramfs'])
                    self.assertFalse(receipt['physical_mac_tested'])
                    self.assertIn(('/usr/bin/lsinitramfs','/boot/initrd.img-'+KERNEL),calls)
                else:
                    with self.assertRaises(ValueError):mod.audit(root,capture)


    def test_all_shipped_initrds_including_slot_copy_choice_are_verified(self):
        mod=checker(); newer='6.12.123+deb13-amd64'
        for bad in (False,True):
            with self.subTest(bad=bad), tempfile.TemporaryDirectory() as directory:
                root=self._root(directory)
                (root/'boot'/('initrd.img-'+newer)).write_bytes(b'new-slot-initrd')
                calls=[]
                def capture(args):
                    calls.append(tuple(args))
                    if '-W' in args: return 'install ok installed\t20250410-2\t28978\n'
                    if '-S' in args: return 'firmware-intel-graphics: /'+FIRMWARE+'\n'
                    if '--verify' in args: return ''
                    if args[0]=='/usr/bin/lsinitramfs':
                        kernel=args[1].split('/boot/initrd.img-',1)[1]
                        value=listing(kernel=kernel)
                        return value.replace(BOOT_IN_IMAGE,'wrong-script') if kernel==newer and bad else value
                    raise AssertionError(args)
                if bad:
                    with self.assertRaisesRegex(ValueError,'initramfs'):mod.audit(root,capture)
                else:
                    proof=mod.audit(root,capture)
                    self.assertEqual(proof['initramfs']['kernel'],KERNEL)
                    self.assertEqual([row['kernel'] for row in proof['all_initrds']],[KERNEL,newer])
                    self.assertIn(('/usr/bin/lsinitramfs','/boot/initrd.img-'+newer),calls)


if __name__=='__main__': unittest.main()
