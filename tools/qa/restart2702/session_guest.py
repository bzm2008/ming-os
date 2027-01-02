"""One-time offline, unprivileged desktop session QA for a disposable guest."""
import importlib.util
import hashlib
import stat
import json
import os
from pathlib import Path
import pwd
import re
import subprocess
import sys
import time

OUTPUT = Path('/home/ming/.cache/ming-qa-2702-session')
FIXTURE = Path('/usr/lib/ming-os/qa-2702-session')
READY_POINT = (619, 647)


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def guard(sha):
    require(sys.platform == 'linux' and sys.flags.isolated
            and os.getuid() == os.geteuid() == 1000
            and pwd.getpwuid(1000).pw_name == 'ming' and Path.home() == Path('/home/ming')
            and re.fullmatch(r':[0-9]+(?:\.0)?', os.environ.get('DISPLAY', ''))
            and bool(os.environ.get('DBUS_SESSION_BUS_ADDRESS')), 'private desktop session only')
    dmi = Path('/sys/class/dmi/id')
    for name, value in [('sys_vendor', 'QEMU'), ('product_name', 'Ming2702QA'),
                        ('product_version', 'desktop')]:
        require((dmi / name).read_text().strip() == value, 'wrong virtual machine')
    require(subprocess.check_output(['/usr/bin/systemd-detect-virt', '--vm'], timeout=3).strip()
            in (b'kvm', b'qemu') and not Path('/run/live/medium').is_mount()
            and 'boot=live' not in Path('/proc/cmdline').read_text()
            and Path('/etc/ming-ota-slot').read_text().strip() == 'A', 'installed slot A only')
    build = json.loads(Path('/etc/ming-os-build.json').read_bytes())
    require(re.fullmatch('[a-f0-9]{40}', sha) and build['source_commit'] == sha
            and build['version'] in ('27.0.2','27.0.3') and build['architecture'] == 'amd64', 'wrong build')
    require((Path.home() / '.config/ming-os/oobe-account-done').read_text().strip() == 'configured',
            'owner not configured')
    require(OUTPUT.parent.resolve(strict=True) == OUTPUT.parent, 'unsafe result directory')
    # mkdir also rejects stale results on a later login. Only this disposable
    # home holds the one-shot state; the product configuration is untouched.
    OUTPUT.mkdir(mode=0o700)
    os.umask(0o077)


def desktop_ready():
    from Xlib.display import Display
    display = Display()
    try:
        root = display.screen().root
        deadline = time.monotonic() + 150
        # The host moves its QEMU USB tablet only after run.signin has verified
        # the actual second desktop. No terminal, blind click, or shell IPC.
        while time.monotonic() < deadline:
            geom = root.get_geometry()
            pointer = root.query_pointer()
            if ((geom.width, geom.height, geom.depth) == (1280, 800, 24)
                    and abs(pointer.root_x - READY_POINT[0]) <= 1
                    and abs(pointer.root_y - READY_POINT[1]) <= 1):
                time.sleep(2)
                return
            time.sleep(.2)
        raise TimeoutError('desktop not released for QA')
    finally:
        display.close()


def execute(name, args, timeout):
    script = FIXTURE / (name + '.py')
    try:
        result = subprocess.run(['/usr/bin/python3', '-IB', str(script), *args],
                                env={**os.environ, 'MING_DISPOSABLE_VM': '1'},
                                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                timeout=timeout)
    except subprocess.TimeoutExpired:
        return dict(status='timeout', line=[])
    # Keep only line indices in our own probe, never arbitrary trace text,
    # notification body, session details, command output, or credentials.
    lines = re.findall(rb'File "' + re.escape(os.fsencode(script)) + rb'", line (\d+)',
                       result.stderr)
    return dict(status='passed' if result.returncode == 0 else 'failed',
                returncode=result.returncode, line=[int(i) for i in lines[-4:]])


def session_checks():
    """Read only the properties used by the owner policy. Never request a credential."""
    def query(*args):
        result = subprocess.run(args, timeout=8, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        return result.stdout.decode().strip() if result.returncode==0 else ""
    seat = query("/usr/bin/loginctl", "show-user", "ming", "-p", "Display", "--value")
    fields = ("Active","Remote","LockedHint","Seat","User","Type")
    properties = []
    if re.fullmatch(r"[a-zA-Z0-9]{1,24}",seat):
        properties = query("/usr/bin/loginctl", "show-session", seat,
                           *(arg for k in fields for arg in ("-p", k))).splitlines()
    def active(service):
        return query("/usr/bin/systemctl", "is-active", service)
    public = query("/usr/local/sbin/ming-ota-ab", "public-status")
    try:
        state = json.loads(public)
    except ValueError:
        state = None
    pin = Path("/etc/ming-update/scallion-recovery-pin.json")
    f = pin.lstat()
    relay = Path("/run/ming-scallion-recovery.sock").lstat()
    return dict(local_seat=set(properties)=={"Active=yes","Remote=no","LockedHint=no",
                    "Seat=seat0","User=1000","Type=x11"},
                private_layout_unreadable=not os.access("/etc/ming-update/slots.json",os.R_OK),
                public_ab=state==dict(ready=True,strategy="ab_slot",active_slot="A",inactive_slot="B"),
                status_service=active("ming-ota-ab-public-status.service")=="active",
                firewall=active("ming-owned-firewall.service")=="active",
                pinned_site=stat.S_ISREG(f.st_mode) and f.st_nlink==1 and f.st_uid==f.st_gid==0 and
                    stat.S_IMODE(f.st_mode)==0o644 and not os.access(pin,os.W_OK) and
                    hashlib.sha256(pin.read_bytes()).hexdigest()=="2f005d2e94e277d7f4ccd3938534a8bb7a3b3f64add9555c115c122cb7f31683",
                private_relay=stat.S_ISSOCK(relay.st_mode) and relay.st_uid==relay.st_gid==0 and
                    stat.S_IMODE(relay.st_mode)==0o600 and active("ming-scallion-recovery.socket")=="active")


def main(sha):
    guard(sha)
    result = dict(source_commit=sha, state='pending', passed=False, probes={})
    released = False
    try:
        missing = [name for name in ('PIL', 'Xlib', 'dbus') if importlib.util.find_spec(name) is None]
        if not Path('/usr/bin/notify-send').is_file():
            missing.append('notify-send')
        if missing:
            result.update(state='missing-dependencies', missing=missing)
            return False
        desktop_ready()
        released = True
        result['state'] = 'complete'
        if json.loads(Path("/etc/ming-os-build.json").read_bytes())["version"] == "27.0.3":
            result['capabilities'] = session_checks()
        result['probes']['dock'] = execute('dock', [sha, str(OUTPUT / 'dock')], 25)
        result['probes']['notify'] = execute('notify', [str(OUTPUT / 'notify')], 75)
        if result['probes']['notify']['status'] == 'passed':
            # The policy probe locks the real session: it must always be last.
            result['probes']['notify_policy'] = execute(
                'notify_policy', [sha, str(OUTPUT / 'notify_policy')], 100)
        result['passed'] = (set(result['probes']) == {'dock', 'notify', 'notify_policy'}
                            and all(row['status'] == 'passed' for row in result['probes'].values()))
    except Exception as exc:
        result.update(state='runner-error', error=type(exc).__name__)
    finally:
        (OUTPUT / 'session.json').write_text(json.dumps(result, indent=2))
    return released


def stop_guest():
    # Active unprivileged local session only. Nothing elevates credentials;
    # if logind declines, the host uses the existing GUI power path after a
    # bounded wait. This is just the second-boot report acquisition shutdown.
    subprocess.run(['/usr/bin/busctl', '--system', 'call', 'org.freedesktop.login1',
                    '/org/freedesktop/login1', 'org.freedesktop.login1.Manager',
                    'PowerOff', 'b', 'false'], timeout=10,
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


if __name__ == '__main__':
    if main(sys.argv[1]):
        stop_guest()
