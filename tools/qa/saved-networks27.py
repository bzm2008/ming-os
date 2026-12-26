"""Real profile transactions on a private bus in a disposable Debian CI container."""
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import time
import uuid


def exercise():
    # Refuse to run against a developer desktop or a host system bus.
    if not (Path('/.dockerenv').is_file() and os.geteuid() == 0 and
            os.getenv('GITHUB_ACTIONS') == 'true' and
            os.getenv('DBUS_SESSION_BUS_ADDRESS', '').startswith('unix:') and
            not Path('/run/dbus/system_bus_socket').exists()):
        raise SystemExit('requires isolated CI container and private dbus-run-session')
    os.environ['DBUS_SYSTEM_BUS_ADDRESS'] = os.environ['DBUS_SESSION_BUS_ADDRESS']
    os.environ['LC_ALL'] = 'C.UTF-8'
    with tempfile.TemporaryDirectory() as tmp:
        config = Path(tmp) / 'NetworkManager.conf'
        config.write_text('[main]\nplugins=keyfile\ndns=none\nrc-manager=unmanaged\n'
                          '[keyfile]\nunmanaged-devices=*\npath=' + tmp + '/profiles\n')
        process = subprocess.Popen(['NetworkManager', '--no-daemon', '--config', str(config)],
                                   stdout=subprocess.DEVNULL)
        try:
            for _ in range(40):
                if process.poll() is not None:
                    raise RuntimeError('isolated NetworkManager stopped')
                if subprocess.run(['nmcli', 'general', 'status'], stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, timeout=4).returncode == 0:
                    break
                time.sleep(.25)
            else:
                raise RuntimeError('private NetworkManager did not start')
            sys.path.insert(0, 'assets')
            controller = runpy.run_path('assets/ming-device-control.py')['DeviceController']()
            assert controller.saved_wifi_profiles() == []
            name = '示例网络:相同名称'
            ids = [str(uuid.uuid4()) for _ in range(2)]
            for uid in ids:
                subprocess.run(['nmcli', 'connection', 'add', 'type', 'wifi', 'ifname',
                                'mingqa0', 'ssid', name, 'con-name', name, 'autoconnect',
                                'no', 'connection.uuid', uid], check=True, timeout=8)
            for locale in ('C', 'C.UTF-8'):
                values = subprocess.check_output(['env', 'LC_ALL=' + locale, 'nmcli', '-t',
                        '-f', 'UUID,TYPE,DEVICE,AUTOCONNECT,NAME', 'connection', 'show'])
                print(locale, repr(values), flush=True)
            profiles = {p['uuid']:p for p in controller.saved_wifi_profiles()}
            assert set(profiles) == set(ids)
            assert all(p['name'] == name and not p['active'] and not p['auto']
                       for p in profiles.values()), profiles
            assert not controller.change_wifi_profile(profiles[ids[0]], 'auto')
            assert controller.change_wifi_profile(profiles[ids[0]], 'forget')
            updated = {p['uuid']:p for p in controller.saved_wifi_profiles()}
            assert updated[ids[0]]['auto'] and updated[ids[1]] == profiles[ids[1]]
            assert not controller.change_wifi_profile(updated[ids[0]], 'forget')
            assert controller.saved_wifi_profiles() == [profiles[ids[1]]]
            print('PASS: duplicate names, UUID selection, autoconnect, stale rejection, forget')
        finally:
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=10)


if __name__ == '__main__':
    exercise()
