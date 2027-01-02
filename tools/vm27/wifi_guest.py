"""Guest-only, one-boot access point for the offline vm27 Wi-Fi check."""
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import time


LAB = Path('/var/lib/ming-qa-wifi')
RUNTIME = Path('/run/ming-qa-wifi')
SSID = 'Ming Home'
NAMESPACE = 'ming-qa-ap'
AP = ('ip', 'netns', 'exec', NAMESPACE)
ADDRESS = '192.0.2.20'
EVENTS = Path('/home/mingtester/.local/state/ming-os/wifi-connect.jsonl')


def check(ok):
    if not ok:
        raise RuntimeError


def command(*args):
    return subprocess.check_output(args, universal_newlines=True, timeout=8, stderr=subprocess.DEVNULL).strip()


def mark(value):
    with open('/dev/ttyS0', 'w') as serial:
        serial.write('MING_QA_WIFI:' + value + '\n')


def isolated(interfaces, prefix=()):
    devices = json.loads(command(*prefix, 'ip', '-j', 'link'))
    check({d['ifname'] for d in devices} == {'lo', *interfaces})
    for family in ('-4', '-6'):
        routes = json.loads(command(*prefix, 'ip', '-j', family, 'route', 'show', 'table', 'all'))
        for route in routes:
            if route.get('type') in ('unreachable', 'blackhole', 'prohibit'):
                continue
            check(route.get('dst') != 'default' and 'gateway' not in route and 'via' not in route
                  and route.get('dev') in {'lo', *interfaces})


def identify():
    check(os.geteuid() == 0 and Path('/sys/class/dmi/id/product_name').read_text().strip() == 'MingQAWifi'
          and Path('/sys/class/dmi/id/sys_vendor').read_text().strip() == 'QEMU'
          and not Path('/run/live/medium').exists() and not EVENTS.exists()
          and Path('/etc/ming-ota-slot').read_text().strip() == 'A')
    receipt = json.loads(Path('/etc/ming-os-build.json').read_bytes())
    check(receipt['profile'] == 'beta-candidate' and receipt['release_eligible'] is True
          and receipt['version'] == '27.0.0-rc.3' and receipt['architecture'] == 'amd64'
          and re.fullmatch('[0-9a-f]{40}',receipt['source_commit'])
          and re.fullmatch('2700-rc3-'+receipt['source_commit'][:12]+r'-[0-9]{8}T[0-9]{6}Z',receipt['build_id'])
          and receipt['build_id'] == (LAB/'pending').read_text()
          and Path('/home/mingtester').is_dir() and int(command('id', '-u', 'mingtester')) >= 1000)
    for mount in ('/', '/home'):
        check(re.fullmatch(r'/dev/vda\d+', command('findmnt', '-nro', 'SOURCE', '-T', mount)))
    isolated(set())
    check(not Path('/sys/module/mac80211_hwsim').exists()
          and not list(Path('/sys/class/ieee80211').glob('phy*')) and not command('ip', 'netns', 'list'))
    (LAB/'pending').rename(LAB/'started')


def radios():
    command('modprobe', 'mac80211_hwsim', 'radios=2')
    command('udevadm', 'settle', '--timeout=6')
    phys = sorted(Path('/sys/class/ieee80211').glob('phy*'))
    check(len(phys) == 2)
    names = []
    for phy in phys:
        device = (phy/'device').resolve(strict=True)
        check(re.fullmatch(r'hwsim\d+', device.name)
              and device == (Path('/sys/class/mac80211_hwsim')/device.name).resolve(strict=True))
        interface, = (device/'net').iterdir()
        check((interface/'phy80211').resolve(strict=True) == phy.resolve(strict=True))
        names.append(interface.name)
    station, ap = names
    # The additional hwsim monitor has no network path. Leave it down.
    extra = {'hwsim0'} if Path('/sys/class/net/hwsim0').exists() else set()
    isolated({station, ap, *extra})
    command('ip', 'netns', 'add', NAMESPACE)
    command('iw', 'phy', phys[1].name, 'set', 'netns', 'name', NAMESPACE)
    isolated({station, *extra})
    isolated({ap}, AP)
    return station, ap, extra


def start_ap(ap):
    # The config exists only on tmpfs. No secret is passed as an argument,
    # environment variable, status marker or service log message.
    RUNTIME.mkdir(mode=0o700)
    config = RUNTIME/'hostapd.conf'
    key = LAB/'one-use'
    config.write_text(f'interface={ap}\ndriver=nl80211\nssid={SSID}\nhw_mode=g\nchannel=1\n'
                      'auth_algs=1\nwpa=2\nwpa_key_mgmt=WPA-PSK\nrsn_pairwise=CCMP\n'
                      f'wpa_passphrase={key.read_text()}\n')
    key.unlink()
    command(*AP, 'ip', 'link', 'set', 'lo', 'up')
    command(*AP, 'ip', 'addr', 'add', '192.0.2.1/24', 'dev', ap)

    def launch(program, *args):
        return subprocess.Popen([*AP, 'env', f'LD_LIBRARY_PATH={LAB}/lib', LAB/program, *args],
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    hostapd = launch('hostapd', config)
    for _ in range(40):
        check(hostapd.poll() is None)
        if 'type AP' in command(*AP, 'iw', 'dev', ap, 'info'):
            break
        time.sleep(.25)
    else:
        raise RuntimeError
    bssid = json.loads(command(*AP, 'ip', '-j', 'link', 'show', 'dev', ap))[0]['address']
    check(re.fullmatch(r'(?:[a-f0-9]{2}:){5}[a-f0-9]{2}', bssid))
    dnsmasq = launch('dnsmasq', '--keep-in-foreground', '--conf-file=/dev/null', '--port=0',
                     '--no-resolv', '--no-hosts', '--bind-interfaces', '--except-interface=lo',
                     f'--interface={ap}', '--dhcp-authoritative', '--dhcp-option=3', '--dhcp-option=6',
                     f'--dhcp-range={ADDRESS},{ADDRESS},255.255.255.0,1h',
                     f'--dhcp-leasefile={RUNTIME}/leases', f'--pid-file={RUNTIME}/dnsmasq.pid')
    time.sleep(1)
    check(hostapd.poll() is None and dnsmasq.poll() is None)
    return hostapd, dnsmasq, bssid


def visible(station, bssid):
    # NetworkManager's normal startup populates this cache. Never request a scan.
    rows = command('nmcli', '-t', '-e', 'no', '-f', 'SSID,SECURITY,BSSID', 'device',
                   'wifi', 'list', 'ifname', station, '--rescan', 'no').splitlines()
    if not rows:
        return False
    check(rows == [f'{SSID}:WPA2:{bssid.upper()}']
          and '802-11-wireless' not in command('nmcli', '-g', 'TYPE', 'connection', 'show')
          and 'Not connected' in command('iw', 'dev', station, 'link'))
    return True


def associated(station, ap, bssid):
    if not command('nmcli', '-g', 'GENERAL.STATE', 'device', 'show', station).startswith('100 '):
        return False
    link = command('iw', 'dev', station, 'link')
    check(f'Connected to {bssid} ' in link and f'SSID: {SSID}' in link)
    mac = Path(f'/sys/class/net/{station}/address').read_text().strip()
    peer = command(*AP, 'iw', 'dev', ap, 'station', 'get', mac)
    check(re.search(r'authorized:\s+yes\b', peer) and re.search(r'associated:\s+yes\b', peer))
    if not (RUNTIME/'leases').is_file():
        return False
    leases = (RUNTIME/'leases').read_text().splitlines()
    return (any(row.split()[1:3] == [mac, ADDRESS] for row in leases)
            and command('nmcli', '-g', 'IP4.ADDRESS', 'device', 'show', station) == ADDRESS+'/24')


def main():
    os.umask(0o077)
    os.environ.update(PATH='/usr/sbin:/usr/bin:/sbin:/bin', LC_ALL='C')
    step = 'identity'
    try:
        identify()
        step = 'radios'
        station, ap, extra = radios()
        step = 'ap'
        hostapd, dnsmasq, bssid = start_ap(ap)
        # Allow NetworkManager to start only after the AP has its own namespace.
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as notify:
            notify.sendto(b'READY=1', os.environ['NOTIFY_SOCKET'].replace('@', '\0', 1))
        step = 'visibility'
        deadline = time.monotonic()+75
        while time.monotonic() < deadline:
            time.sleep(1)
            try:
                if visible(station, bssid):
                    break
            except subprocess.CalledProcessError:
                continue  # NetworkManager may still be starting.
        else:
            raise RuntimeError
        isolated({station, *extra})
        isolated({ap}, AP)
        mark('ready')
        step = 'association'
        deadline = time.monotonic()+240
        while time.monotonic() < deadline:
            time.sleep(1)
            check(hostapd.poll() is None and dnsmasq.poll() is None)
            if associated(station, ap, bssid):
                isolated({station, *extra})
                isolated({ap}, AP)
                mark(f'linked {station} {bssid}')
                while True:
                    time.sleep(60)  # Keep the AP active until normal shutdown.
        raise RuntimeError
    except Exception:
        if step != 'identity' or Path('/sys/class/dmi/id/product_name').read_text().strip() == 'MingQAWifi':
            mark('failed-'+step)
        raise SystemExit(1) from None


if __name__ == '__main__':
    main()
