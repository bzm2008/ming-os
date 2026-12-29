#!/usr/bin/python3
"""Disconnected Linux session only. Export fixed result codes, never prompts or secrets."""
import asyncio
import base64
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import re
import resource
import runpy
import secrets
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

HERE = Path(__file__).resolve()
INSTALLED = HERE == Path('/usr/local/lib/ming-qa-skylight/keyring.py')
BASE = Path('/usr/local/lib/ming-os') if INSTALLED else HERE.parents[3]/'system/ming-ai'
ASSETS = BASE if INSTALLED else HERE.parents[3]/'assets'
BROWSER = Path('/usr/lib/ming-os/ming-browser-host') if INSTALLED else HERE.parents[3]/'apps/ming-browser/native-host/ming-browser-host'
UI_STAGES = ('reader-guard','reader-import','reader-app','reader-window','reader-preview',
               'reader-button','reader-account','reader-text','reader-disabled','reader-pending',
               'reader-reply','reader-timeout','reader-subprocess')
UI_STAGES += ('reader-auth','reader-revision','reader-keyring','reader-offline',
              'reader-network-timeout','reader-denied','reader-server','reader-unavailable')
UI_STAGES += ('reader-broker-unavailable','reader-expired','reader-premature-404','reader-launch',
              'reader-helper','reader-finish','reader-broken-pipe','reader-io','reader-json',
              'reader-shape','reader-panel')
UI_FAILURES = tuple(mode + '-' + step for mode in ('ok','offline','legacy') for step in UI_STAGES)
CHECKS = ('isolated','daemon','empty','login','reread','reader-api','reader','offline','legacy','denied',
          'search-dismissed','switched','cancelled','stale','expired','logout','no-plaintext')
QUIET = dict(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
progress = []


def check(value):
    if not value:
        raise RuntimeError('probe')


def passed(name):
    check(name == CHECKS[len(progress)])
    progress.append(name)
    print(name, flush=True)


def isolated():
    check(sys.flags.isolated and sys.platform == 'linux' and __debug__
          and 1000 <= os.getuid() == os.geteuid() < 60000
          and socket.if_nameindex() == [(1,'lo')] and not Path('/proc/net/route').read_text().splitlines()[1:]
          and os.environ.get('DISPLAY') and os.statvfs('/dev/shm').f_bavail > 128)
    check(any(line.split()[1:3] == ['/dev/shm','tmpfs'] for line in Path('/proc/mounts').read_text().splitlines()))
    if INSTALLED:
        check(Path('/sys/class/dmi/id/product_name').read_text().strip() == 'MingQAApps'
              and Path('/etc/ming-ota-slot').read_text().strip() == 'A'
              and not Path('/run/live/medium').exists())
    else:
        check(os.environ.get('MING_ISOLATED_LAB') == 'yes'
              and os.environ.get('MING_NETWORK_NAMESPACE') == str(os.stat('/proc/self/ns/net').st_ino))


def ticket():
    encoded = base64.urlsafe_b64encode(json.dumps({'exp': time.time()+600}).encode()).decode().rstrip('=')
    return 'local.' + encoded + '.' + secrets.token_urlsafe(32)


class Site:
    """No HTTP listeners. The only upstream transport is an in-memory async context."""
    def __init__(self, module):
        self.api = module
        self.tokens = [ticket(), ticket()]
        self.current = 0
        self.code = secrets.token_urlsafe(24)
        self.behavior = 'ok'
        self.calls = []
        self.waiting = asyncio.Event()
        self.closed = asyncio.Event()

    @asynccontextmanager
    async def request(self, client, method, path, **kwargs):
        headers = {}
        status = 200
        token = self.tokens[self.current]
        if (method,path) == ('POST',self.api.DEVICE):
            self.code = secrets.token_urlsafe(24)
            result = dict(deviceCode=self.code, userCode='LOCAL1', interval=1, expiresIn=60,
                          verificationUrl='https://sca-hub.cn/device/authorize')
        elif (method,path) == ('GET',self.api.DEVICE+'/'+self.code):
            result = dict(status='approved', token=token, user={'username':'Synthetic'})
        else:
            check(kwargs['headers']['Authorization'] == 'Bearer '+token)
            self.calls.append(path)
            if path == self.api.MODEL_API+'/usage':
                if self.behavior == 'offline':
                    raise OSError('isolated')
                result = {'mode':'free'}
            elif path == self.api.DESKTOP_CHAT:
                data = kwargs['json']
                check(data['model'] == 'free' and method == 'POST')
                if self.behavior == 'legacy':
                    status = 404
                if self.behavior == 'expired':
                    status = 401
                if self.behavior == 'wait':
                    self.waiting.set()
                    try:
                        await asyncio.sleep(30)
                    finally:
                        self.closed.set()
                headers = {'X-Request-ID':kwargs['headers']['Idempotency-Key'], 'X-Scallion-Billing-Source':'free'}
                result = {'choices':[{'message':{'content':'LOCAL_RESULT'}}]}
            else:
                raise RuntimeError('unexpected request')

        class Content:
            async def iter_chunked(self, size):
                yield json.dumps(result).encode()

        yield SimpleNamespace(status=status, headers=headers, content=Content(), content_type='application/json')


def start_keyring(home):
    import dbus
    bus = dbus.SessionBus(private=True)
    check(not bus.name_has_owner('org.freedesktop.secrets'))
    command = ['/usr/bin/gnome-keyring-daemon','--components=secrets',
               '--control-directory='+os.environ['GNOME_KEYRING_CONTROL']]
    subprocess.run(command+['--unlock'], input=secrets.token_hex(32).encode(), check=True, timeout=8, **QUIET)
    subprocess.run(command+['--start'], stdin=subprocess.DEVNULL, check=True, timeout=8, **QUIET)
    for _ in range(40):
        if bus.name_has_owner('org.freedesktop.secrets'):
            break
        time.sleep(.1)
    daemon = dbus.Interface(bus.get_object('org.freedesktop.DBus','/org/freedesktop/DBus'),'org.freedesktop.DBus')
    pid = int(daemon.GetConnectionUnixProcessID('org.freedesktop.secrets'))
    proc = Path('/proc')/str(pid)
    check(int(daemon.GetConnectionUnixUser('org.freedesktop.secrets')) == os.getuid())
    check((proc/'comm').read_text().strip() == 'gnome-keyring-d' and (home/'data/keyrings').is_dir())
    bus.close()
    return pid


def dismiss():
    """Only send Escape to a verified test-owned Zenity window. Never grant a search."""
    def run(*args):
        return subprocess.run(['/usr/bin/xdotool', *args], stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=3).stdout.decode().strip()
    for _ in range(55):
        for window in run('search','--onlyvisible','--name','单次联网搜索').splitlines():
            if not window.isdigit():
                continue
            pid = run('getwindowpid',window)
            if not pid.isdigit():
                continue
            proc = Path('/proc')/pid
            if ((proc/'exe').resolve() == Path('/usr/bin/zenity').resolve()
                    and proc.stat().st_uid == os.getuid()
                    and int((proc/'stat').read_text().split(') ',1)[1].split()[1]) == os.getpid()):
                check(b'LOCAL_QUERY' not in (proc/'cmdline').read_bytes())
                run('windowfocus','--sync',window)
                check(run('getwindowfocus') == window)
                run('key','Escape')
                return
        time.sleep(.14)
    raise TimeoutError()


async def exercise(home):
    import aiohttp
    sys.path[:0] = [str(BASE),str(ASSETS)]
    import ming_sca as api
    import ming_sca_settings as settings

    site = Site(api)
    ring = api.SecretTool()
    broker = api.ScaBroker(home, keyring=ring, desktop=True, request_upstream=site.request)
    await broker.start()
    local = asyncio.to_thread

    def safe(value):
        text = json.dumps(value, ensure_ascii=False)
        check(all(t not in text for t in site.tokens) and 'Bearer ' not in text)
        return value

    async def login():
        pending = await local(settings.begin)
        check(await local(settings.poll, pending, threading.Event()) == 'approved')
        return safe(await local(settings.session))['revision']

    async def ask(revision):
        return safe(await local(settings._request, 'POST','/v1/chat/completions',
            {'model':'auto','messages':[{'role':'user','content':'LOCAL_ONLY'}]},
            app='papyrus', revision=revision))

    async def rejected(revision, code):
        try:
            await ask(revision)
        except settings.AccountError as error:
            check(error.code == code and str(error) == settings.ACCOUNT_ERRORS[code])
            return
        raise RuntimeError('not rejected')

    async def reader(revision):
        path = BASE/'ming-reader/summary.py' if INSTALLED else HERE.parents[3]/'apps/ming-reader/summary.py'
        packet = {'confirmed':runpy.run_path(str(path))['preview']('SYNTHETIC'), 'revision':revision}
        proc = await asyncio.create_subprocess_exec('/usr/bin/python3','-IB',str(path),'send',
            stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE)
        raw, errors = await asyncio.wait_for(proc.communicate(json.dumps(packet).encode()),10)
        check(proc.returncode == 0 and not errors)
        return safe(json.loads(raw))

    async def graphical(mode):
        if not INSTALLED:
            return
        app = await asyncio.create_subprocess_exec('/usr/bin/python3','-IB',str(HERE.with_name('reader_ui.py')),mode,
                                                 stdin=subprocess.DEVNULL, **QUIET)
        try:
            try:
                code = await asyncio.wait_for(app.wait(), 25)
            except asyncio.TimeoutError:
                code = 21
            if code:
                label = UI_STAGES[code - 10] if 10 <= code < 10 + len(UI_STAGES) else 'reader-subprocess'
                print(mode + '-' + label, flush=True)
                raise RuntimeError('reader UI failed')
        finally:
            if app.returncode is None:
                app.kill()
                await app.wait()

    try:
        check(await ring.lookup() is None and not (await local(settings.session))['loggedIn'])
        passed('empty')
        revision = await login()
        check((await ring.lookup())['token'] == site.tokens[0])
        passed('login')
        check((await api.SecretTool().lookup())['token'] == site.tokens[0]
              and (await local(settings.session))['revision'] == revision)
        passed('reread')
        check(await reader(revision) == {'answer':'LOCAL_RESULT'})
        passed('reader-api')
        await graphical('ok')
        passed('reader')
        site.behavior = 'offline'
        check((await reader(revision)) == {'error':settings.ACCOUNT_ERRORS['offline']})
        await graphical('offline')
        passed('offline')
        site.behavior = 'legacy'
        check((await reader(revision)) == {'error':settings.ACCOUNT_ERRORS['chat_unavailable']})
        await graphical('legacy')
        n = 2 if INSTALLED else 1
        cycle = [api.MODEL_API+'/usage',api.DESKTOP_CHAT] * n
        check(site.calls == cycle + [api.MODEL_API+'/usage'] * n + cycle)
        passed('legacy')
        site.behavior = 'ok'
        count = len(site.calls)
        await local(settings.preferences, ('papyrus.chat',False))
        await rejected(revision,'denied')
        check(len(site.calls)==count)
        await local(settings.preferences, ('papyrus.chat',True))
        passed('denied')
        host = runpy.run_path(str(BROWSER))
        task = asyncio.create_task(local(host['handle_search'], {'type':'search','query':'LOCAL_QUERY'}))
        await local(dismiss)
        check(await asyncio.wait_for(task, 6) == {'ok':False,'error':'denied'} and len(site.calls)==count)
        passed('search-dismissed')
        site.behavior = 'wait'
        task = asyncio.create_task(ask(revision))
        await asyncio.wait_for(site.waiting.wait(), 5)
        site.current = 1
        new = await login()
        check(new != revision and (await ring.lookup())['token'] == site.tokens[1])
        passed('switched')
        try:
            await asyncio.wait_for(task, 5)
        except settings.AccountError:
            pass
        else:
            raise RuntimeError('old reply accepted')
        await asyncio.wait_for(site.closed.wait(), 3)
        passed('cancelled')
        count = len(site.calls)
        await rejected(revision,'conflict')
        check(count==len(site.calls))
        passed('stale')
        site.behavior = 'expired'
        await rejected(new,'expired')
        check(not (await local(settings.session))['loggedIn'])
        passed('expired')
        await local(settings.logout)
        check(await ring.lookup() is None and not (await local(settings.session))['loggedIn'])
        passed('logout')
        for path in home.rglob('*'):
            if not path.is_symlink() and path.is_file():
                check(path.stat().st_size < 8*1024*1024)
                raw = path.read_bytes()
                check(all(secret.encode() not in raw for secret in site.tokens))
        passed('no-plaintext')
    finally:
        await broker.close()


def child():
    isolated()
    home = Path.home()
    check(re.fullmatch(r'/dev/shm/ming-sky-[a-z0-9_]{8}',str(home)) and home.resolve()==home
          and home.stat().st_uid==os.getuid() and stat.S_IMODE(home.stat().st_mode)==0o700
          and str(home)==os.environ['XDG_RUNTIME_DIR'] and str(home/'data')==os.environ['XDG_DATA_HOME']
          and os.environ['DBUS_SESSION_BUS_ADDRESS'].startswith('unix:'))
    passed('isolated')
    pid = start_keyring(home)
    passed('daemon')
    try:
        asyncio.run(asyncio.wait_for(exercise(home), 95))
    finally:
        try:
            if Path(f'/proc/{pid}/comm').read_text().strip() == 'gnome-keyring-d':
                os.kill(pid,signal.SIGTERM)
        except (FileNotFoundError, ProcessLookupError):
            pass


def launch():
    isolated()
    with tempfile.TemporaryDirectory(prefix='ming-sky-',dir='/dev/shm') as tmp:
        home = Path(tmp)
        env = dict(HOME=tmp, PATH='/usr/bin:/bin', LANG='C.UTF-8', XDG_RUNTIME_DIR=tmp,
                   XDG_DATA_HOME=str(home/'data'), XDG_CACHE_HOME=str(home/'cache'),
                   XDG_CONFIG_HOME=str(home/'config'), GNOME_KEYRING_CONTROL=str(home/'keyring'),
                   LC_ALL='C.UTF-8', GDK_BACKEND='x11', GTK_A11Y='none', TMPDIR=tmp,
                   DISPLAY=os.environ['DISPLAY'], XAUTHORITY=os.environ.get('XAUTHORITY',str(Path.home()/'.Xauthority')))
        if not INSTALLED:
            env['MING_ISOLATED_LAB']='yes'
            env['MING_NETWORK_NAMESPACE']=os.environ['MING_NETWORK_NAMESPACE']
        for name in ('data','cache','config','keyring'):
            (home/name).mkdir(mode=0o700)
        proc = subprocess.run(['/usr/bin/dbus-run-session','--','/usr/bin/python3','-IB',str(HERE),'child'],
                              env=env,cwd=tmp,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=120)
        names = proc.stdout.decode('ascii').splitlines()
        if (proc.returncode and names and names[-1] in UI_FAILURES
                and tuple(names[:-1]) == CHECKS[:len(names)-1]):
            print('failed-at', names[-1], flush=True)
            return False
        check(tuple(names)==CHECKS[:len(names)])
        if proc.returncode or tuple(names)!=CHECKS:
            print('failed-at', CHECKS[min(len(names),len(CHECKS)-1)], flush=True)
            return False
    check(not home.exists())
    print('private-keyring-passed',flush=True)
    return True


if __name__ == '__main__':
    resource.setrlimit(resource.RLIMIT_CORE,(0,0))
    if sys.argv[1:]==['child']:
        child()
    elif not sys.argv[1:]:
        raise SystemExit(0 if launch() else 1)
    else:
        raise SystemExit(2)
