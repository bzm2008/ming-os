"""Ming 27 update inbox. Only the user agent writes this display cache.

Neither the elevated package helper nor the system updater trusts this file.
No installation, privilege prompt or reboot is possible from the periodic path.
"""
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import tempfile
import time

APP_LABELS = {
    'ming-papyrus-workbench': 'Papyrus 文档工作台', 'ming-recorder': '铭录',
    'ming-calculator': '铭算', 'ming-checksum': '文件校验', 'ming-search': 'Ming 智能搜索',
    'ming-care': '铭卫', 'ming-tools': 'Ming 工具', 'ming-share': '铭传',
    'firefox-esr': '若蘅浏览器内核', 'eog': '照片', 'mpv': '视频',
    'gnome-text-editor': '文本编辑器', 'simple-scan': '扫描', 'file-roller': '压缩管理器',
}
VERSION = re.compile(r'[0-9][a-zA-Z0-9.+:~_-]{0,127}')
SYSTEM = '/usr/local/bin/ming-update'
HELPER = '/usr/local/sbin/ming-app-update'
CENTER = '/usr/local/bin/ming-updates'
BACKOFF = (300, 900, 3600, 7200, 14400)
CACHEDIR = Path.home() / '.cache/ming-update'
PREFS = Path.home() / '.config/ming/update-inbox.json'


def load(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > 262144:
                return {}
            data = json.loads(stream.read(262145))
            return data if isinstance(data, dict) else {}
    except (ValueError, OSError, RecursionError):
        return {}


def write(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False, encoding='utf-8')
    try:
        with handle:
            json.dump(data, handle, ensure_ascii=False, allow_nan=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(handle.name, path)
    finally:
        if os.path.exists(handle.name):
            os.unlink(handle.name)


def preferences():
    base = load(Path.home()/'.config/ming/settings.json').get('update')
    cfg = dict(base) if isinstance(base, dict) else {}
    cfg.update(load(PREFS))
    return dict(auto_check=cfg.get('auto_check') is not False,
                metered_ok=cfg.get('metered_ok') is True,
                notify=cfg.get('notify') is not False,
                check_interval_hours=cfg.get('check_interval_hours') if
                type(cfg.get('check_interval_hours')) == int and 1 <= cfg['check_interval_hours'] <= 168 else 6)


@contextlib.contextmanager
def exclusive(directory, name):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(directory/name, os.O_CREAT | os.O_NOFOLLOW | os.O_WRONLY | os.O_NONBLOCK, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def capture(argv, timeout=8):
    try:
        r = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout,
                           env=dict(os.environ, LC_ALL='C.UTF-8'), universal_newlines=True, errors='replace')
        return r.stdout.strip() if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def network():
    state = capture(['/usr/bin/nmcli', '-g', 'STATE', 'general'])
    if state is None or not state.startswith('connected') or 'local only' in state:
        return 'offline'
    reading = capture(['/usr/bin/nmcli', '-t', '-f', 'GENERAL.METERED', 'device', 'show'])
    if reading is None or re.search(r'GENERAL.METERED:yes', reading):
        return 'metered'
    return 'online'


def available_apps():
    """Use the candidate selected by APT, not arbitrary versions or stale catalogue text."""
    import apt
    cache = apt.Cache(memonly=True)
    result = []
    try:
        for name, label in APP_LABELS.items():
            if name not in cache:
                continue
            pkg = cache[name]
            if not pkg.is_installed or not pkg.is_upgradable or not pkg.candidate:
                continue
            candidate = pkg.candidate
            if not candidate.downloadable or not any(o.trusted for o in candidate.origins):
                continue
            if not VERSION.fullmatch(candidate.version):
                continue
            result.append(dict(name=name, label=label, installed=pkg.installed.version,
                               candidate=candidate.version, size=candidate.size))
        return result
    finally:
        cache.close()


def busy(name, uid=None, proc=Path('/proc')):
    markers = {'ming-papyrus-workbench': ('ming-papyrus', 'papyrus-workbench'),
               'ming-recorder': ('ming-recorder/',), 'ming-calculator': ('ming-calculator/',),
               'ming-checksum': ('ming-checksum/',), 'ming-search': ('ming-search/',),
               'firefox-esr': ('firefox-esr', '/firefox')}
    for task in proc.iterdir():
        if not task.name.isdecimal() or int(task.name) == os.getpid():
            continue
        try:
            if uid is not None and task.stat().st_uid != uid:
                continue
            # Interpret only the executable / script, never log or retain arguments.
            args = (task/'cmdline').read_bytes()[:2048].decode(errors='replace').split('\0')
            location = args[0]
            if 'python' in Path(location).name:
                location = next((arg for arg in args[1:] if arg and not arg.startswith('-')), '')
            if Path(location).name == name or any(item in location for item in markers.get(name, ())):
                return True
        except (OSError, ValueError):
            continue
    return False


def quiet():
    # Do not display a notification above a fullscreen application or a recording.
    if (CACHEDIR/'dnd').is_file() or busy('ming-recorder', os.getuid()):
        return True
    active = capture(['/usr/bin/xprop','-root','_NET_ACTIVE_WINDOW'],3) or ''
    window = re.search(r'0x[0-9a-fA-F]+', active)
    if not window:
        return True
    return '_NET_WM_STATE_FULLSCREEN' in (capture(
        ['/usr/bin/xprop','-id',window.group(0),'_NET_WM_STATE'],3) or '')


def stamp(value):
    return value if type(value) is int and 0 <= value < 253402300800 else 0


def valid_apps(values):
    if not isinstance(values,list):
        return []
    result = {}
    for a in values:
        if not isinstance(a,dict) or not isinstance(a.get('name'),str) or a['name'] not in APP_LABELS:
            continue
        if not all(isinstance(a.get(k),str) and VERSION.fullmatch(a[k]) for k in ('installed','candidate')):
            continue
        result[a['name']] = dict(name=a['name'],label=APP_LABELS[a['name']],installed=a['installed'],
                                  candidate=a['candidate'],size=stamp(a.get('size')))
    return list(result.values())


def summary(old, now, system, apps, state, restart, checked=False):
    """None means a provider failed. A successful empty list clears that provider."""
    rows = valid_apps(old.get('apps') if apps is None else apps)
    version = old.get('system_version','') if system is None else system
    version = version if isinstance(version,str) and VERSION.fullmatch(version) else ''
    identity = [version, bool(restart), sorted((r['name'], r['candidate']) for r in rows)]
    fingerprint = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    same = fingerprint == old.get('fingerprint')
    count = len(rows) + bool(version)
    return dict(schema=1,system_version=version,apps=rows,count=count,fingerprint=fingerprint,
                restart_required=bool(restart), status=state or ('ready' if count or restart else 'current'),
                checked_at=now if checked else stamp(old.get('checked_at')),
                snoozed_until=stamp(old.get('snoozed_until')) if same else 0,
                notified=old.get('notified') is True if same else False)


def defer(directory=CACHEDIR, clock=time.time):
    with exclusive(directory,'inbox.lock'):
        path=directory/'summary-v1.json'
        data=load(path)
        if data.get('schema') == 1:
            data.update(notified=False,snoozed_until=int(clock())+4*3600)
            write(path,data)


def check_system(directory, background):
    # ming-update performs the OTA signature, build, channel and upgrade checks.
    env = dict(os.environ, MING_UPDATE_INBOX='1')
    if background:
        env['MING_UPDATE_BACKGROUND_CHECK']='1'
    try:
        result = subprocess.run([SYSTEM,'check'],env=env,timeout=180,stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
    except (OSError,subprocess.SubprocessError):
        return None
    data = load(directory/'check-result.json')
    if result.returncode or not isinstance(data.get('available'),bool):
        return None
    if not data['available']:
        return ''
    value = data.get('version')
    if data.get('ready') is not True or not isinstance(value,str) or not VERSION.fullmatch(value):
        return None
    return value


def notice(data, now, prefs):
    if (not prefs['notify'] or not (data['count'] or data['restart_required']) or
            data['notified'] or now < data['snoozed_until'] or quiet()):
        return
    labels = [a['label'] for a in data['apps'][:3]]
    if data['system_version']:
        labels.insert(0,'Ming OS '+data['system_version'])
    title = '重启后生效' if data['restart_required'] else '有 %d 项更新' % data['count']
    result = capture(['/usr/bin/notify-send','-a','Ming 更新中心','-i','system-software-update',
                      title,'、'.join(labels)+'　点击右下角更新图标查看。'])
    data['notified'] = result is not None


def check(directory=CACHEDIR, manual=False, local_only=False, clock=time.time):
    now = int(clock())
    prefs = preferences()
    path = directory/'summary-v1.json'
    try:
        with exclusive(directory,'inbox.lock'):
            old=load(path)
            if not (manual or local_only or prefs['auto_check']):
                return 0
            if not (manual or local_only) and now < stamp(old.get('next_check')) <= now+665280:
                if (old.get('count') or old.get('restart_required')) and not old.get('notified'):
                    data = summary(old,now,None,None,old.get('status'),old.get('restart_required'))
                    notice(data,now,prefs)
                    if data['notified']:
                        old['notified']=True
                        write(path,old)
                return 0
            link = 'local' if local_only else network()
            if link == 'metered' and not (manual or prefs['metered_ok']):
                return 0
            offline = link == 'offline'
            if offline and old.get('status') == 'offline' and not manual:
                return 0
            system = None if local_only or offline else check_system(directory, not manual)
            try:
                apps = available_apps()
            except (ImportError, OSError, RuntimeError, ValueError, SystemError):
                apps = None
            pending = load(directory/'pending-boot.json')
            restart = Path('/run/reboot-required').exists() or bool(
                pending.get('boot') and pending['boot'] == boot_id())
            state = (old.get('status') if local_only else 'offline' if offline else
                     'error' if system is None and apps is None else
                     'partial' if system is None or apps is None else '')
            if local_only and state in ('current','ready'):
                state=''
            okay = system is not None and apps is not None
            data=summary(old,now,system,apps,state,restart,okay)
            failures = 0 if okay else min(5,stamp(old.get('failures'))+1)
            data['failures'] = old.get('failures',0) if local_only else failures
            if local_only:
                data['next_check']=stamp(old.get('next_check'))
            elif offline:
                data['next_check']=now+60
            elif failures:
                data['next_check']=now+BACKOFF[failures-1]
            else:
                interval=prefs['check_interval_hours']*3600
                data['next_check']=now+interval+secrets.randbelow(interval//5+1)-interval//10
            if manual:
                data['notified']=True
            elif not local_only:
                notice(data,now,prefs)
            write(path,data)
            if manual and system is None:
                print('未连接网络，显示上次结果。' if offline else '未能获取有效系统清单，已保留上次结果。')
                return 1
            return 0
    except BlockingIOError:
        print('另一项更新检查正在运行，请稍后查看。')
        return 2


def boot_id():
    try:
        return Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    except OSError:
        return ''


def conclude(directory=CACHEDIR):
    with exclusive(directory,'inbox.lock'):
        path=directory/'summary-v1.json'
        old=load(path)
        info=load(directory/'check-result.json')
        restart = info.get('update_type')=='major' or Path('/run/reboot-required').exists()
        if restart:
            write(directory/'pending-boot.json', {'boot':boot_id()})
        data=summary(old,int(time.time()),'',None,None,restart)
        data['next_check']=int(time.time())+300
        write(path,data)
    return check(directory,local_only=True)


def watch():
    # Polling is cheap: no subprocess until due, no retained GTK or APT cache.
    if Path('/run/live/medium').is_dir():
        return 0
    boot_seconds = float(Path('/proc/uptime').read_text().split()[0])
    time.sleep(max(0,120-boot_seconds)+secrets.randbelow(20))
    with exclusive(CACHEDIR,'watch.lock'):
        while True:
            try:
                check()
            except Exception as e:
                print('更新检查暂时不可用', type(e).__name__,flush=True)
            time.sleep(60)
