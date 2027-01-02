"""One fresh, fully disconnected, installed X11 session. No user-provided arguments."""
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tempfile
import time

ROOT = Path('/usr/local/lib/ming-qa-skylight')
HOME = Path('/home/mingtester')
OUT = HOME/'.cache/ming-skylight-results'
SOURCES = ('skylight_guest', 'workspace_guest', 'candidate_identity', 'keyring', 'session', 'reader_ui', 'workflow')
RESULTS = ('ready', 'keyring', 'dbus', 'firefox', 'closed')
XPI = '/usr/share/mozilla/extensions/{ec8030f7-c20a-464f-9b0e-13a3a9e97384}/ming-browser@ming-os.xpi'


def check(value):
    if not value:
        raise RuntimeError('isolated desktop check')


def identity(commit):
    import pwd
    check(__debug__ and sys.flags.isolated and sys.platform=='linux' and Path(__file__) == ROOT/'skylight_guest.py'
          and os.getuid()==os.geteuid() and 1000 <= os.getuid() < 60000
          and Path.home() == HOME and HOME.resolve()==HOME and HOME.stat().st_uid == os.getuid()
          and pwd.getpwuid(os.getuid()).pw_name=='mingtester'
          and Path('/sys/class/dmi/id/sys_vendor').read_text().strip()=='QEMU'
          and Path('/sys/class/dmi/id/product_name').read_text().strip()=='MingQAApps'
          and set(os.listdir('/sys/class/net'))=={'lo'} and not Path('/run/live/medium').exists()
          and Path('/etc/ming-ota-slot').read_text().strip()=='A'
          and 'boot=live' not in Path('/proc/cmdline').read_text().split())
    for path in (ROOT, *(ROOT/(name+'.py') for name in SOURCES)):
        check(path.resolve(strict=True)==path and path.stat().st_uid==0 and not path.stat().st_mode & 0o022)
    build = json.loads(Path('/etc/ming-os-build.json').read_bytes())
    check(build['profile']=='release-candidate' and build['version']=='27.0.0'
          and runpy.run_path(str(ROOT/'candidate_identity.py'))['match'](build,commit))


def execute(name, timeout):
    result = subprocess.run(['/usr/bin/python3','-IB',str(ROOT/(name+'.py'))],
                            stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL,timeout=timeout)
    return result.returncode, result.stdout


def firefox():
    import workflow
    old = os.environ.copy()
    with tempfile.TemporaryDirectory(prefix='firefox-', dir=str(OUT)) as tmp:
        folder = Path(tmp)
        try:
            env = {key:old[key] for key in ('DISPLAY','XAUTHORITY','XDG_RUNTIME_DIR','DBUS_SESSION_BUS_ADDRESS',
                    'XDG_CURRENT_DESKTOP','LANG','LC_ALL','DESKTOP_SESSION') if key in old}
            env.setdefault('XAUTHORITY',str(HOME/'.Xauthority'))
            os.environ.clear()
            os.environ.update(env,HOME=tmp,XDG_DATA_HOME=tmp+'/.local/share',XDG_CACHE_HOME=tmp+'/.cache',
                              XDG_CONFIG_HOME=tmp+'/.config',PATH='/usr/local/bin:/usr/bin:/bin')
            workflow.OUT = folder
            workflow.firefox(folder)
            check(workflow.REPORT['firefox_active'] is True and workflow.REPORT['extension_version']=='0.7.7')
            # Confirm the active entry came from the actual system install.
            addons = json.loads((folder/'firefox/extensions.json').read_bytes())['addons']
            entry, = [row for row in addons if row['id']=='ming-browser@ming-os']
            check(entry['active'] is True and entry['path']==XPI and not entry['userDisabled']
                  and not entry['appDisabled'])
            return workflow.REPORT['extension_sha256']
        finally:
            os.environ.clear()
            os.environ.update(old)


def run(commit):
    identity(commit)
    sys.path.insert(0,str(ROOT))
    import workspace_guest
    import keyring
    limit = time.monotonic()+65
    while not workspace_guest.session_ready():
        check(time.monotonic() < limit)
        time.sleep(.5)
    OUT.mkdir(mode=0o700)
    data = {name:False for name in RESULTS}
    data.update(ready=True, keyring_step='unstarted', extension='')
    try:
        code, raw = execute('keyring',135)
        data['keyring'] = code == 0 and raw == b'private-keyring-passed\n'
        if data['keyring']:
            data['keyring_step']='ok'
        else:
            step = raw.decode('ascii','ignore').split()
            data['keyring_step'] = (step[-1] if len(step)==2 and step[0]=='failed-at'
                                     and step[-1] in keyring.CHECKS + keyring.UI_FAILURES else 'unknown')
        code, raw = execute('session',55)
        if code==0:
            data['dbus'] = json.loads(raw)==dict(legacy_chat=True,stream=True,private=True,
                                                cancellation=True,fixture_only=True)
        data['extension'] = firefox()
        data['firefox'] = True
        identity(commit)
        data['closed'] = workspace_guest.session_ready()
    finally:
        (OUT/'report').write_text(json.dumps(data))
        (OUT/'done').touch()


if __name__ == '__main__':
    try:
        check(len(sys.argv)==2 and re.fullmatch('[a-f0-9]{40}',sys.argv[1]))
        run(sys.argv[1])
    except Exception:
        raise SystemExit(1) from None
