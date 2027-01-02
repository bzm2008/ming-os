"""Provision and read back a one-boot fixture on the new vm27 CI disk only."""
import hashlib
import json
import os
from pathlib import Path
import re

from update_fixture import appliance, identity, require
from wifi_guest import EVENTS, LAB, SSID


UNIT = '/etc/systemd/system/ming-qa-wifi.service'
WANT = '/etc/systemd/system/multi-user.target.wants/ming-qa-wifi.service'
UNIT_TEXT = f"""[Unit]
Description=Local two-radio Wi-Fi fixture for disposable Ming CI guest
After=local-fs.target systemd-udev-trigger.service
Before=NetworkManager.service
ConditionPathExists={LAB}/pending
[Service]
Type=notify
ExecStart=/usr/bin/python3 -I -B {LAB}/wifi_guest.py
TimeoutStartSec=60
LimitCORE=0
StandardOutput=null
StandardError=null
""".encode()


def check_vm(vm, phase):
    identity(vm)
    require(os.environ.get('CI') == 'true' and vm.wifi_check and not (
        vm.usb_check or vm.online_check or vm.update_check) and vm.size == (1280, 800)
        and phase in ('installed', 'wifi-local'), 'expected the dedicated offline CI run')
    # Fail closed on any additional device, port forwarding, host attachment,
    # alternate boot source or second disk. The dedicated workflow uses BIOS.
    expected = ['qemu-system-x86_64', '-machine', 'q35,accel=kvm', '-cpu', 'host',
                '-m', str(vm.memory), '-smp', '4', '-vga', 'std', '-display', 'none',
                '-nic', 'none', '-no-reboot', '-device', 'qemu-xhci', '-device', 'usb-tablet',
                '-qmp', f'unix:{vm.work}/qmp,server=on,wait=off',
                '-drive', f'file={vm.disk},if=virtio,format=qcow2',
                '-serial', f'file:{vm.work}/{phase}.serial']
    if phase == 'wifi-local':
        expected += ['-smbios', 'type=1,manufacturer=QEMU,product=MingQAWifi']
    media = json.loads((vm.out/f'{phase}-media.json').read_bytes())
    require(vm.proc.args == expected + ['-boot', 'order=c'] and media['phase'] == phase
            and media['firmware'] == 'bios' and media['network'] == 'none'
            and media['drives'] == [dict(name='disposable.qcow2', type='qcow2', readonly=False)],
            'unexpected Wi-Fi guest configuration')


def payload():
    root = Path(os.environ.get('MING_WIFI_QA_ROOT', ''))
    require(root.is_absolute() and root.resolve() == root and root != Path('/'),
            'expected an isolated Debian package export')
    programs = root/'usr/sbin'
    libraries = root/'usr/lib/x86_64-linux-gnu'
    files = [(programs/name, LAB/name, 0o700) for name in ('hostapd', 'dnsmasq')]
    for path in sorted(libraries.glob('lib*.so.*')):
        require(re.fullmatch(r'lib[\w.+-]+\.so\.[\w.+-]+', path.name), 'unexpected library name')
        files.append((path, LAB/'lib'/path.name, 0o600))
    for path, _, _ in files:
        require(path.is_file() and path.resolve() == path and not path.stat().st_mode & 0o022,
                'expected unmodified Debian ELF files')
        with path.open('rb') as stream:
            header = stream.read(20)
        require(header[:6] == b'\x7fELF\x02\x01' and header[18:20] == b'\x3e\x00',
                'expected amd64 lab tools')
    return files


def prepare(vm, passphrase):
    check_vm(vm, 'installed')
    files = payload()
    with appliance(vm, False) as (g, build):
        require(not any(g.exists(p) or g.is_symlink(p) for p in (str(LAB), UNIT, WANT, str(EVENTS))),
                'expected a fresh, unused Wi-Fi test installation')
        g.mkdir_mode(str(LAB), 0o700)
        g.mkdir_mode(str(LAB/'lib'), 0o700)
        for path, destination, mode in files:
            g.upload(str(path), str(destination))
            g.chmod(mode, str(destination))
        g.write(str(LAB/'wifi_guest.py'), Path(__file__).with_name('wifi_guest.py').read_bytes())
        g.write(str(LAB/'one-use'), passphrase.encode('ascii'))
        g.chmod(0o600, str(LAB/'one-use'))
        g.write(str(LAB/'pending'), build['build_id'].encode('ascii'))
        g.write(UNIT, UNIT_TEXT)
        g.chmod(0o644, UNIT)
        g.ln_s('../ming-qa-wifi.service', WANT)


def inspect(vm, station, bssid):
    check_vm(vm, 'wifi-local')
    with appliance(vm, True) as (g, build):
        require(g.read_file(str(LAB/'started')).decode() == build['build_id']
                and not g.exists(str(LAB/'one-use')) and not g.exists(str(LAB/'pending')),
                'fixture did not complete its one-time startup')
        # Read only the Settings app event record, never a saved connection.
        path = str(EVENTS)
        require(g.is_file(path) and g.realpath(path) == path and g.filesize(path) <= 8192,
                'missing Settings event evidence')
        rows = [json.loads(line) for line in g.read_file(path).splitlines()]
        events = ['password_prompt_presented', 'connect_started', 'connected']
        require([row['event'] for row in rows] == events and rows[-1]['reason_code'] == 'OK',
                'expected a single, successful GUI submission')
        key = b'ming-wifi-v1\0' + b'\0'.join(x.encode('ascii') for x in (SSID, bssid, station))
        network_id = hashlib.sha256(key).hexdigest()[:32]
        require(all(row['schema'] == 'ming.wifi-connect.ui.v1' and row['security'] == 'WPA2'
                    and row['network_id'] == network_id and row['ifname'] == station
                    and row['bssid'].lower() == bssid for row in rows),
                'Settings events did not match the isolated AP and station')
        return dict(build_id=build['build_id'], events=events, network_id=network_id)
