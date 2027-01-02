"""Offline image-only product test. Never run on a host or a real user's account."""
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import subprocess
import threading
from time import monotonic, sleep

PROOF = Path('/proof')
QA = Path('tools/qa/fprint2702/compile')
PAM = Path('/etc/pam.d')
ROOT = Path('/target')
PROFILE = ['/usr/bin/python3', '-IB', 'tools/iso27/fingerprint-profile']
SOCKET = Path('/run/dbus/system_bus_socket')


def run(*args, **kwargs):
    return subprocess.run(args, check=True, timeout=40, **kwargs)


def guard():
    status = Path('/proc/self/status').read_text()
    assert Path('/.dockerenv').exists() and os.getuid() == 0 and not ROOT.exists()
    assert Path('/opt/fixture-only').is_file() and Path.cwd() == Path('/src') and (PROOF/'common-auth.before').is_file()
    assert re.search(r'^CapEff:\s+0+$', status, re.M) and re.search(r'^NoNewPrivs:\s+1$', status, re.M)
    assert not SOCKET.exists() and not Path('/run/systemd/seats/seat0').exists()
    assert not any(k.startswith('DBUS_') for k in os.environ)
    assert not Path('/dev/bus/usb').exists() and not list(Path('/dev').glob('hidraw*'))
    assert set(x.name for x in Path('/sys/class/net').iterdir()) == {'lo'}
    assert pwd.getpwnam('fpfixture').pw_uid >= 1000


def copy(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(source, target)


def compile_and_install():
    copy(PAM/'lightdm', PROOF/'lightdm.before')
    print('Original LightDM profile:', (PAM/'lightdm').read_text(), flush=True)
    copy('desktop/lock/pam.d/ming-lock', PAM/'ming-lock')
    shutil.copytree(PAM, ROOT/'etc/pam.d', symlinks=True)
    module, = Path('/usr/lib').glob('*/security/pam_fprintd.so')
    for item in (module, Path('/usr/bin/fprintd-enroll')):
        copy(item, ROOT/item.relative_to('/'))
    run(*PROFILE, 'apply', ROOT)
    ROOT.rename('/package-check')
    run(*PROFILE, 'check', '/package-check')
    for name in ('etc/pam.d/lightdm', 'etc/pam.d/ming-fingerprint', 'etc/pam.d/ming-lightdm-method',
                 'usr/local/bin/ming_fingerprint27.py', 'usr/libexec/ming-fingerprint-auth',
                 'usr/lib/ming-os/pam_ming_fingerprint.so'):
        copy(Path('/package-check')/name, Path('/')/name)
    for name in ('lightdm', 'common-auth', 'ming-lightdm-method', 'ming-fingerprint', 'ming-lock'):
        copy(PAM/name, PROOF/name)
    assert (PROOF/'common-auth.before').read_bytes() == (PAM/'common-auth').read_bytes()
    assert 'pam_fprintd' not in (PAM/'common-auth').read_text()
    flags = ['cc', '-std=gnu11', '-Wall', '-Wextra', '-Werror', '-O2']
    libs = subprocess.check_output(['pkg-config', '--cflags', '--libs', 'x11', 'xkbcommon',
                                    'pangocairo', 'cairo-xlib'], text=True).split()
    run(*flags, 'desktop/lock/src/main.c', 'desktop/lock/src/auth.c', 'desktop/lock/src/lock-visual.c',
        '-o', '/opt/ming-lock', *libs, '-lpam')
    run(*flags, QA/'password.c', '-o', '/opt/password', '-lpam')
    run('python3', '-B', 'tests/test_fingerprint2702.py')
    run('python3', '-B', '-m', 'unittest', 'discover', '-s', 'desktop/greeter/lightdm27/tests')


def seat():
    # The sd-login library reads these records in this container's private
    # /run. No mock returns an authentication decision or a fingerprint.
    uid = pwd.getpwnam('lightdm').pw_uid
    for name, data in {
        'seats/seat0': f'ACTIVE=c23\nACTIVE_UID={uid}\n',
        'sessions/c23': f'UID={uid}\nSEAT=seat0\nCLASS=greeter\nSTATE=active\nACTIVE=1\nREMOTE=0\n'
    }.items():
        path = Path('/run/systemd')/name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data)


def no_device():
    from gi.repository import Gio, GLib
    flags = Gio.DBusConnectionFlags
    bus = Gio.DBusConnection.new_for_address_sync('unix:path=' + str(SOCKET),
        flags.AUTHENTICATION_CLIENT | flags.MESSAGE_BUS_CONNECTION, None, None)
    result = bus.call_sync('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus',
        'RequestName', GLib.Variant('(su)', ('net.reactivated.Fprint', 4)), None,
        Gio.DBusCallFlags.NONE, 3000, None).unpack()
    assert result == (1,)
    xml = """<node><interface name="net.reactivated.Fprint.Manager">
      <method name="GetDefaultDevice"><arg type="o" direction="out"/></method>
      </interface></node>"""
    calls = []
    def absent(_conn, _sender, _path, _iface, method, _params, invocation):
        calls.append(method)
        invocation.return_dbus_error('net.reactivated.Fprint.Error.NoSuchDevice', 'QA: no device')
    node = Gio.DBusNodeInfo.new_for_xml(xml)
    assert bus.register_object('/net/reactivated/Fprint/Manager', node.interfaces[0], absent, None, None)
    loop = GLib.MainLoop()
    thread = threading.Thread(target=loop.run, daemon=True)
    thread.start()
    return bus, calls, loop


def verify(calls):
    password = Path('/opt/fixture-only').read_bytes()
    def check(service, text, ok):
        before = len(calls)
        result = run('/opt/password', service, input=text, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        auth, account, cred, prompts, ms = result.stdout.decode('ascii').split()
        print(service, 'auth/account/setcred', auth, account, cred, 'prompts', prompts,
              'first prompt ms', ms, 'sensor probes', len(calls)-before, flush=True)
        assert prompts == '1'
        if ok:
            assert (auth, account, cred) == ('0', '0', '0')
        else:
            assert auth != '0' and account == cred == '-1'
        return float(ms)
    baseline = check('lightdm', password, True)
    assert not calls
    seat()
    timings = [check('lightdm', password, True) for _ in range(3)]
    check('lightdm', b'incorrect-fixture\n', False)
    check('lightdm', b'\n', False)
    check('ming-lock', password, True)
    check('ming-lock', b'\n', False)
    check('ming-lock', b'incorrect-fixture\n', False)
    assert calls == ['GetDefaultDevice']*5, 'check local seat parsing and selector dispatch'
    # 7s is the outer probe alarm. Catch a missing empty-device reply or a
    # 10s PAM scan being started before the user chooses fingerprint login.
    assert max(timings) < 3000
    run('dbus-run-session', '--', 'xvfb-run', '-a', 'python3', '-IB', QA/'settings.py')
    assert len(calls) >= 6
    run('dbus-run-session', '--', 'xvfb-run', '-a', 'python3', '-IB',
        'desktop/greeter/lightdm27/tests/native27.py')
    report = dict(verified=True, common_auth_unchanged=True, gtk_no_sensor=True, lightdm_password=True,
                  locked_out_empty=True, locked_out_wrong=True, lock_password=True,
                  lightdm_no_seat_ms=baseline, lightdm_no_sensor_ms=timings,
                  synthetic_seat=True, synthetic_no_sensor_response=True, greeter_backend_simulated=True,
                  pam_caller_uid=0, lock_screen_interaction=False, production_polkit_tested=False, real_login_session=False, physical_sensor_tested=False)
    (PROOF/'result.json').write_text(json.dumps(report, indent=2) + '\n')


def main():
    guard()
    compile_and_install()
    SOCKET.parent.mkdir(parents=True, exist_ok=True)
    daemon = subprocess.Popen(['dbus-daemon', '--session', '--address=unix:path=' + str(SOCKET),
                               '--nofork', '--nopidfile'])
    try:
        end = monotonic() + 4
        while not SOCKET.exists() and monotonic() < end:
            sleep(.02)
        bus, calls, loop = no_device()
        try:
            verify(calls)
        finally:
            loop.quit()
            bus.close_sync(None)
    finally:
        daemon.terminate()
        daemon.wait(timeout=4)


if __name__ == '__main__':
    main()
