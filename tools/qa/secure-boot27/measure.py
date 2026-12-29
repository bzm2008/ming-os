"""CI only. Compare two fresh OVMF templates against one read-only optical disc."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time

REPORT = Path('/report')
MEDIA = Path('/media')
OVMF = Path('/usr/share/OVMF')
# Never accept a rejection as an expected negative for an arbitrary new build.
UNSIGNED_BASELINE = '8db5408854addf65c3e75434d38b3f05a10a1108155be10250281576e1af8f9b'


def save(name, value):
    (REPORT / (name + '.json')).write_text(json.dumps(value, indent=2, sort_keys=True) + '\n')


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def evidence(serial):
    plain = re.sub(r'\x1b\[[0-9;?]*[A-Za-z]', '', serial)
    rejected = [line for line in plain.splitlines() if re.search(
        r'BdsDxe:\s*failed to (?:load|start) Boot[\dA-F]{4} .*?(?:DVD|CDROM|CD-ROM).*?:\s*'
        r'(?:Access Denied|Security Violation)\s*$', line, re.I)]
    return dict(optical_denial=rejected,
                secure_enabled=bool(re.search(r'secureboot:\s+Secure boot enabled\b', plain, re.I)),
                lockdown=bool(re.search(r'Kernel is locked down from EFI Secure Boot', plain, re.I)),
                linux=bool(re.search(r'Linux version |Debian GNU/Linux|ttyS0|login:|live-boot:', plain, re.I)))


def classify(facts, live, signed):
    if facts['optical_denial']:
        if live or facts['linux'] or facts['secure_enabled'] or facts['lockdown']:
            return 'conflicting-evidence'
        return 'firmware-rejected'
    if live and signed and facts['secure_enabled'] and facts['lockdown']:
        return 'secure-live'
    if live and signed and facts.get('guest_runtime'):
        from live_state import result
        record = facts['guest_runtime']
        if (len(record.get('efivar_hex', [])) == 2 and result(dict(
                SecureBoot=record['efivar_hex'][0], SetupMode=record['efivar_hex'][1],
                lockdown=record.get('lockdown'), lockdown_check=record.get('lockdown_cksum','')+'33')) == record):
            return 'secure-live'
    return 'live-unverified' if live else 'inconclusive'


def check_enrollment(state):
    for name in ('PK', 'KEK', 'db'):
        if not state['certificates'][name]:
            raise ValueError('missing ' + name)
    for name, role in (('KEK', 'KEK'), ('db', 'UEFI')):
        if not any('Microsoft' in item and role in item for item in state['certificates'][name]):
            raise ValueError('unverified Microsoft enrollment ' + name)
    if state['SecureBootEnable'] != '01' or state['unexpected_overrides']:
        raise ValueError('firmware policy unconfirmed')


def enrollment(path):
    from virt.firmware.varstore import autodetect
    variables = autodetect.open_varstore(str(path)).get_varlist()
    names = ('PK', 'KEK', 'db')
    return dict(certificates={n: [item.x509.subject.rfc4514_string() for item in variables[n].sigdb
                                  if item.x509 is not None] for n in names},
                sha256={n: hashlib.sha256(variables[n].data).hexdigest()
                        for n in names + ('dbx',) if n in variables},
                SecureBootEnable=variables['SecureBootEnable'].data.hex() if 'SecureBootEnable' in variables else None,
                unexpected_overrides=[k for k in ('MokSBState', 'MokList', 'MokSBStateRT') if k in variables])


def inspect(iso, work):
    # sbverify --list is only inventory, not a claim of trust.
    subprocess.run(['xorriso', '-osirrox', 'on', '-indev', str(iso), '-extract', '/efi.img',
                    str(work / 'efi'), '-extract', '/live/vmlinuz', str(work / 'kernel')], check=True)
    result = {}
    for name in ('BOOTX64.EFI', 'grubx64.efi', 'mmx64.efi', 'kernel'):
        path = work / name
        if name != 'kernel':
            status = subprocess.run(['mcopy', '-i', str(work / 'efi'), '::/EFI/BOOT/' + name, str(path)])
            if status.returncode and name != 'BOOTX64.EFI':
                continue
            status.check_returncode()
        probe = subprocess.run(['sbverify', '--list', str(path)], stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, universal_newlines=True)
        result[name] = dict(sha256=digest(path), signatures=probe.stdout,
                            listed=probe.returncode == 0 and 'signature 1' in probe.stdout.lower())
    save('pe', result)
    return result


def command(iso, code, nvram, serial, monitor):
    protection = (['-global', 'driver=cfi.pflash01,property=secure,value=on']
                  if code.name == 'OVMF_CODE_4M.secboot.fd' else [])
    return ['qemu-system-x86_64', '-machine', 'q35,accel=kvm,smm=on', '-cpu', 'host', *protection,
            '-m', '4096', '-smp', '2', '-vga', 'std', '-display', 'none', '-nic', 'none',
            '-no-reboot', '-boot', 'order=d,strict=on', '-qmp', f'unix:{monitor},server=on,wait=off',
            '-drive', f'if=pflash,unit=0,format=raw,readonly=on,file={code}',
            '-drive', f'if=pflash,unit=1,format=raw,file={nvram}',
            '-drive', f'if=ide,media=cdrom,format=raw,readonly=on,file={iso}', '-serial', f'file:{serial}']


def verify_media(blocks, iso, code, nvram):
    entries = [item['inserted'] for item in blocks if 'inserted' in item]
    allowed = {str(iso): True, str(code): True, str(nvram): False}
    # Some QEMU versions omit pflash drives from query-block.
    if (sum(item['file'] == str(iso) for item in entries) != 1 or
            any(item['drv'] != 'raw' or allowed.get(item['file']) is not item['ro'] for item in entries)):
        raise ValueError('unexpected QEMU media')


def observe(vm, name, serial):
    deadline = time.monotonic() + 155
    start = time.monotonic()
    sample = 0
    while time.monotonic() < deadline:
        time.sleep(1 if sample < 10 else 3)
        sample += 1
        elapsed = time.monotonic() - start
        frame = vm.capture(name + '-last')
        if sample in (2, 4, 6, 10, 14):
            shutil.copyfile(frame, REPORT / f'{name}-{sample:02d}.png')
        facts = evidence(serial.read_text(errors='replace'))
        if facts['optical_denial'] and elapsed > 12:
            return facts, False
        if elapsed > 12:
            text = subprocess.check_output(['tesseract', str(frame), 'stdout', '-l', 'chi_sim+eng',
                                            '--psm', '11'], stderr=subprocess.DEVNULL,
                                           universal_newlines=True, timeout=15)
            (REPORT / (name + '-last.txt')).write_text(text)
            if re.search('选择安装方式|继续试用|选择安装位置|未分配空间', re.sub(r'\s+', '', text)):
                return facts, True
    return facts, False


def measure(vm, name, iso, work, observer=observe, *, guest_readback=False):
    secure = name == 'enrolled'
    code = OVMF / ('OVMF_CODE_4M.secboot.fd' if secure else 'OVMF_CODE_4M.fd')
    template = OVMF / ('OVMF_VARS_4M.ms.fd' if secure else 'OVMF_VARS_4M.fd')
    nvram = work / 'vars.fd'
    shutil.copyfile(template, nvram)
    serial = REPORT / (name + '.serial')
    monitor = work / 'monitor'
    args = command(iso, code, nvram, serial, monitor)
    if guest_readback:
        if not secure or observer is not observe:
            raise ValueError('the guest witness is only for signed enrolled Live media')
        args.extend(['-device','qemu-xhci','-device','usb-tablet'])
    machine = dict(command=args, code_sha256=digest(code), template_sha256=digest(template))
    if secure:
        machine['before'] = enrollment(nvram)
    save(name, machine)
    try:
        vm.proc = subprocess.Popen(args)
        for attempt in range(100):
            vm.alive()
            if monitor.exists():
                break
            time.sleep(.1)
        with socket.socket(socket.AF_UNIX) as sock:
            sock.settimeout(15)
            sock.connect(str(monitor))
            with sock.makefile('rwb') as vm.stream:
                if 'QMP' not in json.loads(vm.stream.readline()):
                    raise ValueError('missing QMP')
                vm.call('qmp_capabilities')
                machine['kvm'] = vm.call('query-kvm')
                machine['media'] = vm.call('query-block')
                save(name, machine)
                verify_media(machine['media'], iso, code, nvram)
                if machine['kvm']['enabled'] is not True:
                    raise ValueError('KVM unavailable')
                facts, live = observer(vm, name, serial)
                if (guest_readback and live and not facts['optical_denial']
                        and not (facts['secure_enabled'] and facts['lockdown'])):
                    import live_state
                    try:
                        facts['guest_runtime'] = live_state.observe(vm,save)
                    except (ValueError,RuntimeError,subprocess.SubprocessError):
                        # Preserve both the negative observation and ordinary UEFI comparison.
                        facts['guest_runtime'] = None
    finally:
        vm.stop()
    machine.update(facts=facts)
    machine['live' if observer is observe else 'control_witness'] = live
    if secure:
        machine['after'] = enrollment(nvram)
    save(name, machine)
    if secure:
        check_enrollment(machine['after'])
        if (machine['before']['sha256'] != machine['after']['sha256']
                or machine['before']['SecureBootEnable'] not in ('01', None)
                or machine['before']['unexpected_overrides']):
            raise ValueError('unexpected firmware trust store')
    return facts, live


def optical_vm(work):
    sys.path.insert(0, '/src/tools/vm27')
    from run import VM

    class OpticalOnly(VM):
        def __init__(self, work):
            self.work, self.out, self.proc, self.terminal_events = work, REPORT, None, []

    return OpticalOnly(work)


def approved_readback(profile, path, receipt, pe):
    if (not path.is_file() or path.is_symlink() or digest(path) != profile.get('live_efi_sha256')
            or profile['embedded'].get('source_commit') != receipt['source_commit']):
        return False
    data = json.loads(path.read_bytes())
    return (data['commit'] == receipt['source_commit'] and data['schema'] == 1
            and data['boot_payloads_sha256'] == profile['boot_payloads_sha256']
            and data['fat_repeat_match'] is True and data['ship_authorized'] is False
            and all(pe.get(name, {}).get('listed') and pe[name]['sha256'] == data['files'][name]['sha256']
                    for name in ('BOOTX64.EFI','mmx64.efi','grubx64.efi','kernel')))


def main():
    if not Path('/.dockerenv').is_file() or os.geteuid() == 0 or Path.cwd() != Path('/src'):
        raise RuntimeError('requires the isolated non-root QA container')
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    sys.path.insert(0, '/src/tools/vm27')
    from run import verified_iso
    run, commit, sha, size = Path(__file__).with_name('request').read_text().split()
    iso = verified_iso(MEDIA)
    receipt = json.loads((MEDIA / 'build.json').read_bytes())
    if (receipt['version'], receipt['source_commit'], receipt['iso_sha256'], receipt['iso_size']) != (
            '27.0.0', commit, sha, int(size)):
        raise ValueError('unexpected candidate')
    report = dict(candidate=receipt, run=run, installed_system_tested=False, secure_boot_live_verified=False)
    save('result', report)
    with tempfile.TemporaryDirectory() as temp:
        pe = inspect(iso, Path(temp))
    signed = all(pe.get(name, {}).get('listed') for name in ('BOOTX64.EFI', 'grubx64.efi', 'kernel'))
    approved = signed and approved_readback(json.loads((MEDIA/'profile.json').read_bytes()),
                                             MEDIA/'live-efi.json', receipt, pe)
    for name in ('enrolled', 'ordinary'):
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            facts, live = measure(optical_vm(work), name, iso, work,
                                  guest_readback=approved and name == 'enrolled')
        if name == 'enrolled':
            status = classify(facts, live, signed)
            report['runtime_evidence'] = facts.get('guest_runtime')
            report.update(secure_boot_result=status, secure_boot_live_verified=status == 'secure-live')
        else:
            report['ordinary_uefi_live'] = live and not facts['optical_denial'] and not facts['secure_enabled']
        save('result', report)
    print(json.dumps(report, indent=2))
    if not report['ordinary_uefi_live']:
        raise RuntimeError('normal UEFI control unavailable')
    if sha == UNSIGNED_BASELINE and not pe['BOOTX64.EFI']['listed'] and status == 'firmware-rejected':
        print('::warning::Negative control confirmed. This ISO does not support Secure Boot.')
    elif status != 'secure-live':
        raise RuntimeError('Secure Boot could not be verified')


if __name__ == '__main__':
    main()
