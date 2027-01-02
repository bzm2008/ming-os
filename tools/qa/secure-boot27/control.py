"""Non-distributable Debian positive control, isolated from every Ming product ISO."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import measure

BASE = Path('/control/root')
EFI = {'BOOTX64.EFI': 'usr/lib/shim/shimx64.efi.signed',
       'grubx64.efi': 'usr/lib/grub/x86_64-efi-signed/gcdx64.efi.signed'}


def run(*args):
    subprocess.run([str(arg) for arg in args], check=True)


def verify_signed_inputs(work, kernel):
    from cryptography import x509
    from cryptography.hazmat.primitives.serialization import Encoding
    from virt.firmware.varstore import autodetect

    def verify(binary, cert):
        pem = work / 'public.pem'
        pem.write_bytes(cert.public_bytes(Encoding.PEM))
        result = subprocess.run(['sbverify', '--cert', str(pem), str(binary)],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                universal_newlines=True)
        return result.returncode == 0 and 'Signature verification OK' in result.stdout

    template = measure.OVMF / 'OVMF_VARS_4M.ms.fd'
    variables = autodetect.open_varstore(str(template)).get_varlist()
    shim = BASE / EFI['BOOTX64.EFI']
    accepted = []
    for entry in variables['db'].sigdb:
        if entry.x509 is None:
            continue
        subject = entry.x509.subject.rfc4514_string()
        if 'Microsoft' in subject and 'UEFI' in subject and verify(shim, entry.x509):
            accepted.append(subject)
    ca = x509.load_der_x509_certificate((BASE / 'usr/share/shim/debian-uefi-ca.der').read_bytes())
    if not accepted or not verify(BASE / EFI['grubx64.efi'], ca) or not verify(kernel, ca):
        raise ValueError('required Debian or OVMF trust chain unavailable')
    measure.save('signers', dict(ovmf=accepted, debian=ca.subject.rfc4514_string(),
                                 template_sha256=measure.digest(template)))


def build(work):
    kernel, = (BASE / 'boot').glob('vmlinuz-*')
    verify_signed_inputs(work, kernel)
    disc = work / 'disc'
    live = disc / 'live'
    for part in (live, disc / 'boot/grub', disc / '.disk'):
        part.mkdir(parents=True)
    (disc / '.disk/info').write_text('Debian signed optical control only\n')
    shutil.copyfile(kernel, live / 'vmlinuz')
    initrd = work / 'initrd'
    for name in ('bin', 'dev', 'sys'):
        (initrd / name).mkdir(parents=True)
    shutil.copy('/bin/busybox', initrd / 'bin')
    shutil.copy(Path(__file__).with_name('control-init'), initrd / 'init')
    members = ['bin', 'bin/busybox', 'dev', 'sys', 'init']
    module = BASE.parent / 'efivarfs.ko'
    if module.is_file():
        shutil.copyfile(module, initrd / module.name)
        members.append(module.name)
    with (live / 'initrd.img').open('xb') as out:
        subprocess.run(['cpio', '-o', '-H', 'newc', '--owner=0:0'], cwd=initrd,
                       input=('\n'.join(members) + '\n').encode(), stdout=out, check=True)
    (disc / 'boot/grub/grub.cfg').write_text(
        'set timeout=2\nset default=0\nmenuentry "Debian signed optical control" {\n'
        ' linux /live/vmlinuz console=tty0 console=ttyS0,115200 loglevel=7\n'
        ' initrd /live/initrd.img\n}\n')
    # Keep GRUB's BIOS production path. Its own EFI generator is unsigned.
    # Use Debian's signed optical (gcd), not disk (grub), second stage.
    fat = disc / 'efi.img'
    run('mkfs.msdos', '--invariant', '-C', fat, '8192')
    for name in ('EFI', 'EFI/BOOT', 'boot', 'boot/grub'):
        run('mmd', '-i', fat, '::/' + name)
    for name, source in EFI.items():
        run('mcopy', '-i', fat, BASE / source, '::/EFI/BOOT/' + name)
    config = work / 'grub.cfg'
    config.write_text('search --set=root --file /.disk/info\n'
                      'set prefix=($root)/boot/grub\nconfigfile ($root)/boot/grub/grub.cfg\n')
    run('mcopy', '-i', fat, config, '::/boot/grub/grub.cfg')
    iso = work / 'debian-control.iso'
    run('grub-mkrescue', '-d', '/usr/lib/grub/i386-pc', '-o', iso, disc, '--efi-boot', 'efi.img',
        '-efi-boot-part', '--efi-boot-image', '--', '-volid', 'DEBIAN_SB_CONTROL')
    catalog = subprocess.check_output(['xorriso', '-indev', str(iso), '-report_el_torito', 'plain'],
                                      universal_newlines=True)
    (measure.REPORT / 'boot.txt').write_text(catalog)
    if not all(name in catalog for name in ('BIOS', 'UEFI', '/efi.img', '/boot/grub/i386-pc/eltorito.img')):
        raise ValueError('dual catalog missing')
    pe = measure.inspect(iso, work)
    for name, expected in list(EFI.items()) + [('kernel', kernel)]:
        if not pe[name]['listed'] or pe[name]['sha256'] != measure.digest(BASE / expected):
            raise ValueError('unverified optical payload ' + name)
    return iso


def witness(serial):
    return bool(re.search(r'^DEBIAN_CONTROL SecureBoot=1 SetupMode=0 lockdown=none '
                          r'(?:\[integrity\] confidentiality|integrity \[confidentiality\])\s*$',
                          serial, re.M))


def observe(vm, name, serial):
    for index in range(75):
        time.sleep(1)
        if index in (1, 3, 5, 9, 20, 45, 74):
            vm.capture('control-' + str(index))
        log = serial.read_text(errors='replace')
        facts = measure.evidence(log)
        if 'DEBIAN_CONTROL_FAILED' in log or 'DEBIAN_CONTROL ' in log or facts['optical_denial'] or 'Kernel panic' in log:
            time.sleep(.5)
            vm.capture('control-result')
            return facts, witness(log) and 'DEBIAN_CONTROL_FAILED' not in log and 'Kernel panic' not in log
    return facts, False


def main():
    if not Path('/.dockerenv').is_file() or os.geteuid() == 0 or Path.cwd() != Path('/src'):
        raise RuntimeError('isolated non-root QA container required')
    shutil.copyfile('/control/packages.txt', measure.REPORT / 'packages.txt')
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        iso = build(work)
        result = dict(scope='Debian optical control only', iso_sha256=measure.digest(iso),
                      candidate_tested=False, installed_system_tested=False, passed=False)
        measure.save('result', result)
        vm = measure.optical_vm(work)
        facts, observed = measure.measure(vm, 'enrolled', iso, work, observer=observe)
        result.update(facts=facts, efivars_and_lockdown_verified=observed,
                      passed=bool(observed and facts['linux'] and facts['secure_enabled'] and
                                  facts['lockdown'] and not facts['optical_denial']))
        measure.save('result', result)
        print(json.dumps(result, indent=2))
        if not result['passed']:
            raise RuntimeError('positive control incomplete')


if __name__ == '__main__':
    main()
