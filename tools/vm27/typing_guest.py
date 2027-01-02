#!/usr/bin/python3
"""Serial coordinator for the isolated installed-image typing checks.

Only fixed progress codes are relayed. Fixtures use the installed desktop session of the disposable local user.
They use a private synthetic working directory and never receive a host credential.
"""
import json
import os
from pathlib import Path
import pwd
import re
import signal
import socket
import struct
import subprocess
import sys
import time

ROOT = Path('/usr/local/lib/ming-qa-typing')
PROGRAM = ROOT / 'typing_guest.py'
HOME = Path('/home/mingtester')
CACHE = HOME / '.cache'
WIRE = '/run/ming-qa-typing/events'
DMI = 'MingQATyping'
PROBES = {'typing': 420}
STATUS = ('pass', 'fail', 'timeout', 'skipped')
EVENTS = ('session', 'done') + tuple(
    f'{name}-{stage}' for name in PROBES for stage in ('start', *STATUS))
QUIET = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def check(condition):
    if not condition:
        raise RuntimeError('typing check stopped')


def identity(sha):
    check(sys.platform == 'linux' and sys.flags.isolated and os.getuid() == os.geteuid()
          and 1000 <= os.getuid() < 60000 and Path(__file__).resolve() == PROGRAM)
    user = pwd.getpwuid(os.getuid())
    check(user.pw_name == 'mingtester' and Path(user.pw_dir) == HOME
          and HOME.resolve(strict=True) == HOME and HOME.stat().st_uid == os.getuid()
          and Path('/sys/class/dmi/id/sys_vendor').read_text().strip() == 'QEMU'
          and Path('/sys/class/dmi/id/product_name').read_text().strip() == DMI
          and set(os.listdir('/sys/class/net')) == {'lo'}
          and not Path('/run/live/medium').exists()
          and 'boot=live' not in Path('/proc/cmdline').read_text().split()
          and Path('/etc/ming-ota-slot').read_text().strip() == 'A'
          and re.fullmatch('[0-9a-f]{40}', sha))
    build = json.loads(Path('/etc/ming-os-build.json').read_bytes())
    check(build['source_commit'] == sha and build['version'] == '27.0.0-rc.3'
          and build['profile'] == 'beta-candidate' and build['architecture'] == 'amd64'
          and build['release_eligible'] is True
          and re.fullmatch('2700-rc3-' + sha[:12] + r'-[0-9]{8}T[0-9]{6}Z', build['build_id']))
    for path in (PROGRAM, ROOT / 'typing.py', ROOT / 'gtk.py', ROOT / 'electron.cjs', ROOT / 'browser.html', ROOT / 'panel.py'):
        check(path.resolve(strict=True) == path and path.is_file() and path.stat().st_uid == 0
              and not path.stat().st_mode & 0o022)


def session_ready():
    check(os.environ.get('DISPLAY') and Path.home() == HOME
          and CACHE.resolve(strict=True) == CACHE and CACHE.stat().st_uid == os.getuid())
    try:
        data = subprocess.check_output(['/usr/bin/loginctl', 'show-session', 'self',
            '-p', 'Type', '-p', 'Class', '-p', 'Remote', '-p', 'Active', '-p', 'State',
            '-p', 'LockedHint', '-p', 'User'], timeout=5, stderr=subprocess.DEVNULL, universal_newlines=True)
        expected = {'Type':'x11', 'Class':'user', 'Remote':'no', 'Active':'yes',
                    'State':'active', 'LockedHint':'no', 'User':str(os.getuid())}
        if dict(line.split('=', 1) for line in data.splitlines()) != expected:
            return False
        data = subprocess.check_output(['/usr/bin/xprop', '-root', '_NET_SUPPORTING_WM_CHECK'],
                                       timeout=5, stderr=subprocess.DEVNULL, universal_newlines=True)
        return bool(re.search(r'0x[1-9a-f][0-9a-f]*', data))
    except (subprocess.SubprocessError, ValueError):
        return False


def relay(sha):
    # This separate ordinary-user service is opened on the guest serial port
    # by systemd. The socket accepts only this exact runner and fixed enums.
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as channel:
        channel.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
        channel.bind(WIRE)
        channel.settimeout(540)
        for _ in range(4):
            event, metadata, flags, _ = channel.recvmsg(64, socket.CMSG_SPACE(12))
            check(not flags and len(metadata) == 1)
            level, kind, data = metadata[0]
            check(level == socket.SOL_SOCKET and kind == socket.SCM_CREDENTIALS)
            pid, uid, _gid = struct.unpack('iII', data)
            check(uid == os.getuid() and pid > 1)
            command = Path(f'/proc/{pid}/cmdline').read_bytes().split(b'\0')
            check(command == [b'/usr/bin/python3', b'-IB', str(PROGRAM).encode(), sha.encode(), b''])
            check(event in (name.encode() for name in EVENTS))
            print('MING_TYPING:' + event.decode('ascii') + ';', flush=True)
            if event == b'done':
                # ACK over a second socket is unnecessary. The sender remains
                # alive briefly so its kernel credentials and argv are readable.
                return
    raise RuntimeError('too many typing events')


def mark(name):
    check(name in EVENTS)
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as channel:
        channel.sendto(name.encode(), WIRE)


def execute(name, sha):
    proc = subprocess.Popen(['/usr/bin/python3', '-IB', str(ROOT / (name + '.py')), sha],
                            start_new_session=True, **QUIET)
    try:
        return ('pass' if proc.wait(timeout=PROBES[name]) == 0 else 'fail'), True
    except subprocess.TimeoutExpired:
        # SIGTERM gives the probe's finally handlers time to close the exact
        # child sessions it opened. If that fails, don't contaminate another check.
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            if os.getpgid(proc.pid) == proc.pid:
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=5)
        return 'timeout', False


def run(sha):
    deadline = time.monotonic() + 60
    while not (Path(WIRE).is_socket() and session_ready()):
        check(time.monotonic() < deadline)
        time.sleep(.4)
    for name in PROBES:
        destination = CACHE / f'ming-{name}-vm'
        check(not destination.exists() and not destination.is_symlink())
    mark('session')
    safe = True
    for name in PROBES:
        if not safe or not session_ready():
            mark(name + '-start')
            mark(name + '-skipped')
            safe = False
            continue
        # A harmless modifier at the start of each check keeps normal idle
        # settings enabled. Never inject a key while a probe is interacting.
        subprocess.run(['/usr/bin/xdotool', 'key', 'Shift_L'], check=True, timeout=5, **QUIET)
        mark(name + '-start')
        outcome, safe = execute(name, sha)
        mark(name + '-' + outcome)
    mark('done')
    time.sleep(2)


if __name__ == '__main__':
    try:
        check(len(sys.argv) in (2, 3) and (len(sys.argv) == 2 or sys.argv[2] == 'relay'))
        identity(sys.argv[1])
        if len(sys.argv) == 3:
            relay(sys.argv[1])
        else:
            run(sys.argv[1])
    except Exception:
        raise SystemExit(1) from None
