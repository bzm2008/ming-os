"""Fresh optical install and disk-only login in an isolated, enrolled amd64 VM."""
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

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parents[1]
sys.path[:0] = [str(HERE), str(TOOLS/'vm27'), str(TOOLS/'iso27')]
import measure
import run
import signed_live

CODE = measure.OVMF/'OVMF_CODE_4M.secboot.fd'
TEMPLATE = measure.OVMF/'OVMF_VARS_4M.ms.fd'
MEDIA = Path('/media')
REPORT = Path('/report')
OBSERVATIONS = {
    'sbflag': 'cat /sys/firmware/efi/efivars/SecureBoot-*',
    'sbmode': 'cat /sys/firmware/efi/efivars/SetupMode-*',
    'sblock': 'cat /sys/kernel/security/lockdown',
    'sbboot': 'cat /sys/firmware/efi/efivars/BootCurrent-*',
    'sbline': 'cat /proc/cmdline',
    'sbkernel': 'uname -r',
    'sbuser': 'id -u',
}


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def validate_media(blocks, disk, nvram, iso):
    expected = {str(disk): ('qcow2', False), str(CODE): ('raw', True), str(nvram): ('raw', False)}
    if iso:
        expected[str(iso)] = ('raw', True)
    rows = []
    for dev in blocks:
        if 'inserted' not in dev:
            continue
        image = dev['inserted']
        path = image['file']
        require(path in expected and expected.pop(path) == (image['drv'], image['ro'])
                and image['backing_file_depth'] == 0, 'unexpected QMP drive')
        if path == str(disk):
            require(image['image']['virtual-size'] == 48 * 1024**3, 'wrong disposable disk size')
        if path not in (str(CODE), str(nvram)):
            rows.append(dict(name=Path(path).name, type=image['drv'], readonly=image['ro']))
    # QEMU may omit the two pflash drives from query-block.
    require(set(expected) <= {str(CODE), str(nvram)}, 'missing boot medium')
    return rows


def check_store(path, previous):
    state = measure.enrollment(path)
    measure.check_enrollment(state)
    require(set(state['sha256']) == {'PK', 'KEK', 'db', 'dbx'}
            and state['sha256'] == previous['sha256'], 'firmware trust database changed')
    return state['sha256']


def machine(disk, nvram, monitor, serial, iso):
    args = ['qemu-system-x86_64', '-machine', 'q35,accel=kvm,smm=on', '-cpu', 'host',
            '-global', 'driver=cfi.pflash01,property=secure,value=on', '-S', '-no-reboot',
            '-m', '4096', '-smp', '4', '-vga', 'std', '-display', 'none', '-nic', 'none',
            '-device', 'qemu-xhci', '-device', 'usb-tablet', '-qmp', f'unix:{monitor},server=on,wait=off',
            '-serial', f'file:{serial}',
            '-drive', f'if=pflash,unit=0,format=raw,readonly=on,file={CODE}',
            '-drive', f'if=pflash,unit=1,format=raw,file={nvram}',
            '-drive', f'file={disk},if=virtio,format=qcow2']
    if iso:
        args += ['-drive', f'if=ide,media=cdrom,format=raw,readonly=on,file={iso}',
                 '-boot', 'order=d,strict=on']
    return args


class FirstLogin(Exception):
    """Stop the general runner at the final post-login frame, before unrelated app tests."""


class EnrolledVM(run.VM):
    def __init__(self, work, out, iso):
        # Only reuse creation of the empty QCOW. Supply our own protected pflash pair.
        super().__init__(work, out, 'uefi')
        self.iso = iso
        self.nvram = work/'enrolled.fd'
        shutil.copyfile(TEMPLATE, self.nvram)
        self.store = measure.enrollment(TEMPLATE)
        self.phases = []
        self.settings = dict(code_sha256=measure.digest(CODE), template_sha256=measure.digest(TEMPLATE),
                             enrollment=check_store(self.nvram, self.store), smm=True, protected_flash=True,
                             memory_mib=4096, physical_hardware=False)
        measure.save('firmware', self.settings)

    def boot(self, name, iso=None):
        require((name == 'live' and not self.phases and iso == self.iso and self.proc is None)
                or (name == 'installed' and self.phases == ['live'] and iso is None
                    and self.proc.poll() == 0), 'unexpected boot phase')
        self.terminal_events = []
        self.monitor.unlink(missing_ok=True)
        serial = self.work/(name+'.serial')
        db = check_store(self.nvram, self.store)
        args = machine(self.disk, self.nvram, self.monitor, serial, iso)
        self.proc = subprocess.Popen(args)
        for _ in range(120):
            if self.monitor.exists():
                break
            self.alive()
            time.sleep(.1)
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(15)
        self.sock.connect(str(self.monitor))
        self.stream = self.sock.makefile('rwb')
        require('QMP' in json.loads(self.stream.readline()), 'missing QMP')
        self.call('qmp_capabilities')
        require(self.call('query-kvm')['enabled'] is True and not self.call('query-status')['running'],
                'expected paused KVM')
        rows = validate_media(self.call('query-block'), self.disk, self.nvram, iso)
        measure.save(name+'-media', dict(phase=name, firmware='uefi', network='none', drives=rows,
                                        enrollment=db, kvm=True, started_paused=True))
        self.phases.append(name)
        self.call('cont')

    def capture(self, name):
        result = super().capture(name)
        if name == 'desktop':
            require(self.phases == ['live', 'installed'] and all(
                (self.out/(frame+'.png')).is_file()
                for frame in ('summary','finished','greeter','welcome','installed')), 'missing installation evidence')
            raise FirstLogin
        return result


def keycode(c):
    if c.isascii() and c.isalnum():
        return 'shift+'+c.lower() if c.isupper() else c
    return {' ': 'spc', '/': 'slash', '-': 'minus', '*': 'shift+8', '>': 'shift+dot'}[c]


def observe(vm):
    # Actual Ming terminal from the default three-part Dock, ordinary login.
    # Read the efivarfs records in full, including their four attribute bytes.
    vm.click(*run.layout(vm).center(7))
    vm.wait('terminal-private', r'Ming终端|mingtester|ming-pc|mingpc', 30, 2)
    time.sleep(1)
    for output, command in OBSERVATIONS.items():
        for c in command + ' > ' + output:
            vm.key(keycode(c))
        vm.key('ret')
        time.sleep(.5)
    for c in 'exit':
        vm.key(c)
    vm.key('ret')
    time.sleep(2)
    run.normal_power(vm, 'shutdown')
    require(vm.proc.returncode == 0, 'not safely shut down')
    measure.save('after', dict(enrollment=check_store(vm.nvram, vm.store), disk_only_login=True,
                              live_media_detached=True, shutdown=True))


def runtime(data, root, kernel):
    require(data['sbflag'] == bytes.fromhex('0700000001') or data['sbflag'] == bytes.fromhex('0600000001'),
            'SecureBoot not enabled or unreadable')
    require(data['sbmode'] in (bytes.fromhex('0700000000'), bytes.fromhex('0600000000')),
            'SetupMode is not zero or unreadable')
    lockdown = data['sblock'].strip()
    require(lockdown in (b'none [integrity] confidentiality', b'none integrity [confidentiality]'),
            'kernel lockdown not enforced')
    require(data['sbuser'].strip() == b'1000', 'not the fresh owner')
    require(data['sbkernel'].strip() == kernel.encode(), 'unexpected running kernel')
    args = data['sbline'].split()
    require([arg for arg in args if arg.startswith(b'root=')] == [b'root=UUID='+root.encode()]
            and b'boot=live' not in args, 'wrong installed root')
    current = data['sbboot']
    require(len(current) == 6 and current[:4] == bytes.fromhex('06000000'), 'no runtime BootCurrent')
    return dict(SecureBoot=1, SetupMode=0, lockdown='integrity' if b'[integrity]' in lockdown else 'confidentiality',
                BootCurrent='Boot%04X' % int.from_bytes(current[4:], 'little'), owner_uid=1000,
                kernel_release=kernel, slot='A', raw_observation_sha256={
                    name: hashlib.sha256(value).hexdigest() for name,value in data.items()})


def volume_ranges(table, length):
    require(table['label'] == 'gpt' and table['unit'] == 'sectors' and table['sectorsize'] == 512,
            'expected fresh GPT on the synthetic disk')
    parts = {}
    for part in table['partitions']:
        label = part.get('name')
        if label not in ('MING-ROOT-A', 'MING-ESP', 'MING-BOOT', 'MING-HOME'):
            continue
        start, count = part['start'], part['size']
        require(label not in parts and type(start) is type(count) is int and min(start,count)>0
                and (start+count)*512 <= length and
                all(start+count <= a or start >= a+b for a,b in parts.values()), 'ambiguous GPT extent')
        parts[label] = (start, count)
    require(len(parts) == 4, 'required GPT partition missing')
    return {key: (a*512, b*512) for key,(a,b) in parts.items()}


def read_volumes(vm):
    require(vm.proc.poll() == 0 and vm.disk.is_file() and not vm.disk.is_symlink()
            and vm.disk == vm.work/'disposable.qcow2', 'requires stopped test guest')
    raw = vm.work/'guest.raw'
    subprocess.run(['qemu-img','convert','-f','qcow2','-O','raw',vm.disk,raw], check=True, timeout=180)
    table = json.loads(subprocess.check_output(['sfdisk','--json',raw]))['partitiontable']
    parts = {}
    for label, (offset,size) in volume_ranges(table,raw.stat().st_size).items():
        out = vm.work/(label+'.raw')
        opts = f'driver=raw,file.driver=file,file.filename={raw},offset={offset},size={size}'
        subprocess.run(['qemu-img','convert','--image-opts','-O','raw',opts,out],check=True,timeout=180)
        parts[label] = out
    return parts


def read(volume, path):
    # Only the private, stopped VM copy. debugfs is read-only unless explicitly told otherwise.
    return subprocess.check_output(['debugfs','-R','cat '+path,volume],
                                   stderr=subprocess.DEVNULL, timeout=30)


def inspect_disk(vm, build, proof):
    from virt.firmware.varstore import autodetect
    parts = read_volumes(vm)
    root, esp, boot, home = [parts[n] for n in ('MING-ROOT-A','MING-ESP','MING-BOOT','MING-HOME')]
    identity = json.loads(read(root, '/etc/ming-os-build.json'))
    require(identity == {k:v for k,v in build.items() if k not in ('iso_size','iso_sha256')},
            'installed root differs from pinned build')
    layout = json.loads(read(root, '/etc/ming-update/slots.json'))
    uuids = []
    for path, info in ((root,layout['slots']['A']), (boot,layout['boot']), (home,layout['home'])):
        uuid = subprocess.check_output(['blkid','-p','-o','value','-s','UUID',path]).decode().strip()
        require(re.fullmatch('[0-9a-f-]{36}',uuid) and uuid == info['uuid'], 'wrong installed volume')
        uuids.append(uuid)
    require(len(set(uuids)) == 3, 'overlapping volume identities')
    data = {name: read(home,'/mingtester/'+name) for name in OBSERVATIONS}
    # Keep lengths only for diagnosing terminal/efivarfs access failures.
    measure.save('observation-sizes', {name: len(value) for name, value in data.items()})
    kernel_name = proof['files']['kernel']['binary']
    require(re.fullmatch('linux-image-[0-9][a-z0-9.+-]*-amd64',kernel_name), 'invalid kernel package')
    live = runtime(data, uuids[0], kernel_name[len('linux-image-'):])
    measure.save('runtime', live)
    var = autodetect.open_varstore(str(vm.nvram)).get_varlist()
    entries = {name:bytes(var[name].data) for name in var if re.fullmatch('Boot[0-9A-F]{4}',name)}
    vendor = [name for name,raw in entries.items()
              if r'\EFI\Ming_OS\shimx64.efi'.encode('utf-16le').lower() in raw.lower()]
    require(vendor and live['BootCurrent'] in entries, 'missing registered shim or current boot entry')

    def efi(folder, name):
        item = vm.work/(folder+'-'+name)
        subprocess.run(['mcopy','-i',esp,'::/EFI/'+folder+'/'+name,item],check=True,timeout=15)
        return item

    stub = efi('Ming_OS','grub.cfg').read_bytes()
    menu = read(boot, '/grub/grub.cfg')
    require(stub == efi('BOOT','grub.cfg').read_bytes() and uuids[1].encode() in stub.lower()
            and b'configfile' in stub and b'boot=live' not in menu and uuids[0].encode() in menu,
            'wrong boot configuration')
    inputs = {}
    for vendor_name, fallback_name, original in (
            ('shimx64.efi','BOOTX64.EFI','/usr/lib/shim/shimx64.efi.signed'),
            ('grubx64.efi','grubx64.efi','/usr/lib/grub/x86_64-efi-signed/grubx64.efi.signed'),
            ('mmx64.efi','mmx64.efi','/usr/lib/shim/mmx64.efi.signed')):
        item = efi('Ming_OS',vendor_name)
        require(item.read_bytes() == efi('BOOT',fallback_name).read_bytes() == read(root,original),
                'vendor and fallback differ from signed installation package')
        inputs[fallback_name] = item
    kernel = vm.work/'kernel-readback'
    kernel.write_bytes(read(boot, '/ming-slots/A/vmlinuz'))
    inputs['kernel'] = kernel
    hashes = {k:measure.digest(v) for k,v in inputs.items()}
    require(all(hashes[k] == proof['files'][k]['sha256'] for k in ('kernel','BOOTX64.EFI','mmx64.efi')),
            'installed files differ from optical receipt')
    # Validate the installed disk GRUB separately from the optical gcdx64 image.
    ca = vm.work/'shim-unsigned/usr/share/shim/debian-uefi-ca.der'
    ca.parent.mkdir(parents=True)
    shutil.copyfile('/ca/usr/share/shim/debian-uefi-ca.der', ca)
    certs = signed_live.verify_certificates(vm.work, inputs)
    require(certs['debian'] == proof['certificates']['debian'], 'different Debian CA')
    measure.save('installed-chain', dict(sha256=hashes, signer_authorities=certs,
                 current_vendor_entry=live['BootCurrent'] in vendor, registered_shim_entries=vendor,
                 fallback_matches=True, fallback_separately_booted=False,
                 grub_config_sha256=hashlib.sha256(menu).hexdigest()))
    return live


def pin():
    text = (HERE/'installed-request').read_text()
    require(re.fullmatch(r'[1-9][0-9]{5,16} [a-f0-9]{40} [a-f0-9]{64} [1-9][0-9]{8,9}\n',text),
            'unexpected pin')
    source_run, commit, digest, size = text.split()
    iso = run.verified_iso(MEDIA)
    build = json.loads((MEDIA/'build.json').read_bytes())
    require((build['version'],build['profile'],build['source_commit'],build['iso_sha256'],build['iso_size'])
            == ('27.0.0','release-candidate',commit,digest,int(size)), 'unexpected release')
    profile = json.loads((MEDIA/'profile.json').read_bytes())
    proof = MEDIA/'live-efi.json'
    require(profile['run'] == int(source_run) and not proof.is_symlink()
            and profile['live_efi_sha256'] == measure.digest(proof), 'missing signed Live provenance')
    inventory = json.loads(proof.read_bytes())
    require(inventory['commit'] == commit and inventory['boot_payloads_sha256'] ==
            profile['boot_payloads_sha256'] == measure.digest(MEDIA/'sources/boot-payloads.json'),
            'different source inventory')
    return source_run, iso, build, inventory


def main():
    require(Path('/.dockerenv').is_file() and Path.cwd() == Path('/src') and os.geteuid() != 0
            and set(os.listdir('/sys/class/net')) == {'lo'}, 'disconnected non-root CI only')
    os.umask(0o077)
    source_run, iso, build, proof = pin()
    free = shutil.disk_usage('/tmp').free
    report = dict(passed=False, run=source_run, candidate=build, scratch_free=free, physical_hardware=False,
                  installed_system_tested=False, efi_ab_tested=False, publication_authorized=False)
    measure.save('installed-result',report)
    require(free >= 30 * 1024**3, 'private sparse disk space unavailable')
    with tempfile.TemporaryDirectory(dir='/tmp',prefix='ming27-secure-') as temp:
        vm = EnrolledVM(Path(temp), REPORT, iso)
        try:
            try:
                run.exercise(vm, iso, 1)
            except FirstLogin:
                report.update(installed_system_tested=True, disk_only_login=True)
                measure.save('installed-result', report)
                observe(vm)
            else:
                raise RuntimeError('missing authenticated desktop')
            result = inspect_disk(vm,build,proof)
            measure.save('installed-result',dict(report, passed=True, runtime=result,
                                                  secure_boot_installed_verified=True))
        finally:
            vm.stop()


if __name__ == '__main__':
    main()
