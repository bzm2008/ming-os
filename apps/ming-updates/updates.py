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
import shutil
import stat
import subprocess
import tempfile
import time

APP_LABELS = {
    'ming-music': '听岚音乐',
    'ming-papyrus-workbench': 'Papyrus 文档工作台', 'ming-recorder': '铭录',
    'ming-calculator': '铭算', 'ming-checksum': '文件校验', 'ming-search': 'Ming 智能搜索',
    'ming-care': '铭卫', 'ming-tools': 'Ming 工具', 'ming-share': '铭传',
    'ming-backup': '铭备与迁移助手', 'ming-reader': '铭阅', 'ming-media-assist': '字幕与摘要',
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
REBOOT = Path('/run/reboot-required')
ROLLBACK = Path('/run/ming-rollback-required')
RESERVE = 512 * 1024**2
CHECK_STATUS = {
    'offline': '上次检查时网络不可用，请联网后重试。',
    'metered': '计费网络下已暂停自动检查，可手动检查。',
    'partial': '部分来源不可用，已保留已知结果。',
    'error': '未能完成检查，请检查网络和软件源。',
    'local': '本次仅读取了本地应用索引，请联网检查系统。',
    'checking': '正在检查，暂时显示上次结果。',
    'ready': '检查完成',
    'current': '上次检查未发现更新。',
}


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
                           env=dict(os.environ, LC_ALL='C.UTF-8', LANGUAGE='C'), universal_newlines=True, errors='replace')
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
    markers = {'ming-music': ('/usr/share/ming-music',), 'ming-papyrus-workbench': ('ming-papyrus', 'papyrus-workbench'),
               'ming-recorder': ('ming-recorder/',), 'ming-calculator': ('ming-calculator/',),
               'ming-checksum': ('ming-checksum/',), 'ming-search': ('ming-search/',),
               'ming-care': ('ming-care/', '/ming-monitor'),
               'ming-backup': ('ming-backup/', '/ming-migrate'),
               'ming-reader': ('ming-reader/',), 'ming-share': ('ming-share/',),
               'ming-media-assist': ('ming-media-assist/',), 'ming-tools': ('ming-tools/',),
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
            if name == "ming-music" and (location == "/usr/lib/ming-tea/app-editor/node_modules/electron/dist/electron"
                                         and "/usr/share/ming-music" in args[1:3]):
                return True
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
    last = now if checked else stamp(old.get('checked_at'))
    if not state and not last:
        state = 'local'
    return dict(schema=1,system_version=version,apps=rows,count=count,fingerprint=fingerprint,
                restart_required=bool(restart), status=state or ('ready' if count or restart else 'current'),
                checked_at=last,
                snoozed_until=stamp(old.get('snoozed_until')) if same else 0,
                notified=old.get('notified') is True if same else False)


def read_summary(directory, now):
    """Validate the entire snapshot before using counts, timestamps or a retry deadline."""
    raw = load(directory/'summary-v1.json')
    status, rows = raw.get('status'), raw.get('apps')
    checked, restart = raw.get('checked_at'), raw.get('restart_required')
    if (type(raw.get('schema')) is not int or raw['schema'] != 1 or
            not isinstance(status, str) or status not in CHECK_STATUS or
            type(checked) is not int or checked != stamp(checked) or checked > now or
            type(restart) is not bool or type(raw.get('count')) is not int or
            not isinstance(rows, list) or len(rows) > len(APP_LABELS)):
        return {}
    data = summary(raw, now, None, None, status, restart)
    if (len(data['apps']) != len(rows) or data['system_version'] != raw.get('system_version')
            or data['count'] != raw['count'] or data['fingerprint'] != raw.get('fingerprint')):
        return {}
    if status in ('current', 'ready'):
        if not checked or (status == 'ready') != bool(data['count'] or restart):
            return {}
    for key in ('next_check', 'failures'):
        data[key] = stamp(raw.get(key))
    if raw.get('issue') in ('apps', 'system'):
        data['issue'] = raw['issue']
    return data


def disk_free():
    """The archive cache and the installed applications may be on different volumes."""
    readings = []
    for path in ('/', '/var/cache/apt/archives'):
        with contextlib.suppress(OSError):
            readings.append(shutil.disk_usage(path).free)
    return min(readings, default=None)


def space_warning(free, apps=()):
    if free is None:
        return False
    return free < RESERVE + sum(item['size'] for item in apps)


def restart_pending(directory, reported=False):
    pending = load(directory/'pending-boot.json')
    if REBOOT.exists() or ROLLBACK.exists():
        return True
    if pending.get('boot'):
        return pending['boot'] == boot_id()
    return reported


def condition(data, now, interval_hours):
    """Presentation only. An old or partial success is never a current result."""
    status = data.get('status')
    checked = stamp(data.get('checked_at'))
    if status in ('ready', 'current') and checked:
        interval = interval_hours * 3600
        expires = data.get('next_check') or checked + interval
        # The scheduler jitters the interval by at most ten percent.
        if now >= min(expires, checked + interval + interval//10):
            return 'stale'
    return status if status in CHECK_STATUS else 'unknown'


def reason(data, state):
    if state == 'stale':
        return '检查结果已过期，请重新检查。'
    if state == 'partial':
        if data.get('issue') == 'system':
            return '未能验证系统更新清单，请检查网络后重试。'
        if data.get('issue') == 'apps':
            return '无法读取应用索引，请检查软件源。'
    return CHECK_STATUS.get(state, '暂无有效的检查结果。')


def explanation(data, state, low_space=False):
    """Only fixed phrases and aggregate counts may appear in a process argument."""
    parts = [reason(data, state).rstrip('。'), '应用候选数 %d' % len(valid_apps(data.get('apps')))]
    if data.get('system_version'):
        parts.append('有系统候选版本')
    if data.get('restart_required') is True:
        parts.append('等待重启')
    if low_space:
        parts.append('可用空间较少')
    return '请用简短的中文解释更新状态、影响和下一步注意事项，不提供命令。' + '，'.join(parts)


# Keep checks separate from transactions so regular checks cannot evict install results.
EVENTS = {
    'check': CHECK_STATUS,
    'upgrade': {'ok': '应用已更新并核对版本', 'failed': '应用更新未完成', 'cancel': '应用更新未授权'},
    'download': {'ok': '仅下载，尚未安装', 'failed': '下载未完成', 'cancel': '下载未授权'},
    'refresh': {'ok': '应用索引已刷新', 'failed': '应用索引刷新失败', 'cancel': '刷新索引未授权'},
    'system': {'ok': '系统更新已完成', 'pending': '系统更新已准备，需重启'},
}


def history(directory):
    items = load(directory/'history-v1.json').get('items')
    if not isinstance(items, list):
        return []
    result = []
    for item in items[:24]:
        if not isinstance(item, dict) or not stamp(item.get('at')):
            continue
        kind, status = item.get('kind'), item.get('status')
        if (not isinstance(kind, str) or not isinstance(status, str)
                or status not in EVENTS.get(kind, {})):
            continue
        version = item.get('system')
        result.append(dict(at=item['at'], kind=kind, status=status,
                           apps=valid_apps(item.get('apps')),
                           system=version if isinstance(version, str) and VERSION.fullmatch(version) else ''))
    return result


def remember(directory, kind, status, apps=(), system='', at=None):
    """A history write failure must never turn a completed installation into a retry."""
    entry = dict(at=at or int(time.time()), kind=kind, status=status,
                 apps=valid_apps(apps), system=system if isinstance(system, str) and VERSION.fullmatch(system) else '')
    try:
        with exclusive(directory, 'history.lock'):
            items = history(directory)
            checks = [i for i in items if i['kind'] == 'check']
            changes = [i for i in items if i['kind'] != 'check']
            (checks if kind == 'check' else changes).insert(0, entry)
            recent = sorted(checks[:12] + changes[:12], key=lambda i: i['at'], reverse=True)
            write(directory/'history-v1.json', {'items': recent})
        return True
    except OSError:
        return False


def defer(directory=CACHEDIR, clock=time.time):
    with exclusive(directory,'inbox.lock'):
        path=directory/'summary-v1.json'
        now = int(clock())
        data = read_summary(directory, now)
        if data and (data['count'] or data['restart_required']):
            data.update(notified=False,snoozed_until=now+4*3600)
            write(path,data)
            return True
        return False


def check_system(directory, background):
    # ming-update performs the OTA signature, build, channel and upgrade checks.
    env = dict(os.environ, MING_UPDATE_INBOX='1')
    if background:
        env['MING_UPDATE_BACKGROUND_CHECK']='1'
    started = int(time.time())
    try:
        result = subprocess.run([SYSTEM,'check'],env=env,timeout=180,stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
    except (OSError,subprocess.SubprocessError):
        return None
    data = load(directory/'check-result.json')
    if (result.returncode or not isinstance(data.get('available'),bool)
            or not started <= stamp(data.get('checked_at_epoch')) <= int(time.time())):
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


def index_revision():
    """Watch only directory metadata and the dpkg status identity, never apt locks."""
    revision = []
    for name in ('/var/lib/apt/lists', '/var/lib/dpkg/status'):
        try:
            info = os.stat(name, follow_symlinks=False)
            revision.append((info.st_dev, info.st_ino, info.st_mtime_ns))
        except OSError:
            revision.append(None)
    return tuple(revision)


def check(directory=CACHEDIR, manual=False, local_only=False, clock=time.time, index_changed=False):
    now = int(clock())
    prefs = preferences()
    path = directory/'summary-v1.json'
    try:
        with exclusive(directory, 'inbox.lock'):
            old = read_summary(directory, now)
            restart = restart_pending(directory)
            scheduled = not (manual or local_only)
            apps = None
            local_read = False
            if scheduled and prefs['auto_check'] and index_changed:
                # The signed local repository can have a new package even when
                # the network is restricted. Do not wait for the system check
                # to time out before the desktop can display a known candidate.
                local_read = True
                try:
                    apps = available_apps()
                except (ImportError, OSError, RuntimeError, ValueError, SystemError):
                    pass
                if apps:
                    data = dict(old, **summary(old, now, None, apps, 'local', restart))
                    if data['fingerprint'] != old.get('fingerprint'):
                        if old.get('status') in ('partial', 'error', 'metered', 'offline'):
                            data['status'] = old['status']
                        write(path, data)
                        old = data
            if scheduled and (not prefs['auto_check'] or now < old.get('next_check', 0) <= now+665280):
                # Reconcile the badge even across boots with auto-check disabled.
                data = old
                if restart != old.get('restart_required', False):
                    state = old.get('status')
                    if state in ('ready', 'current'):
                        state = ''
                    data = dict(old, **summary(old, now, None, None, state, restart))
                if prefs['auto_check'] and data and not data['notified']:
                    data = dict(data)
                    notice(data, now, prefs)
                if data != old:
                    write(path, data)
                return 0

            link = 'local' if local_only else network()
            paused = link == 'offline' or (scheduled and link == 'metered' and not prefs['metered_ok'])
            if paused and scheduled and old.get('status') == link and old['restart_required'] == restart:
                return 0
            system = None if local_only or paused else check_system(directory, scheduled)
            if scheduled and not paused and not restart and directory == CACHEDIR:
                # No public inbox command, token, URL or cached entitlement.
                try:
                    import beta
                    beta.scheduled(prefs["notify"] and not quiet() and old.get("snoozed_until",0) <= now)
                except (ImportError, OSError):
                    pass
            if restart and system:
                pending = load(directory/'pending-boot.json')
                if (pending.get('boot') and pending['boot'] == boot_id()
                        and pending.get('version') == system):
                    # A staged image is not reported as installed until the next boot.
                    system = ''
            if paused:
                # Failed sources cannot clear a previous verified batch.
                apps = None
            elif not local_read:
                try:
                    apps = available_apps()
                except (ImportError, OSError, RuntimeError, ValueError, SystemError):
                    pass
            now = int(clock())
            okay = system is not None and apps is not None
            if paused:
                state = link
            elif local_only:
                state = old.get('status')
                if apps is None:
                    state = 'partial' if old.get('checked_at') else 'error'
                elif state in ('current', 'ready'):
                    state = ''
                elif old.get('issue') == 'apps':
                    state = 'local'
            elif okay:
                state = ''
            else:
                state = 'error' if system is None and apps is None else 'partial'
            data = summary(old, now, system, apps, state, restart, okay)
            if not paused and apps is None:
                data['issue'] = 'apps'
            elif state == 'partial':
                data['issue'] = 'system'
            if local_only:
                data['failures'] = old.get('failures', 0)
                data['next_check'] = old.get('next_check', 0)
            elif paused:
                data['failures'] = old.get('failures', 0)
                data['next_check'] = now + 60
            elif not okay:
                data['failures'] = min(len(BACKOFF), old.get('failures', 0)+1)
                data['next_check'] = now + BACKOFF[data['failures']-1]
            else:
                data['failures'] = 0
                interval = prefs['check_interval_hours']*3600
                data['next_check'] = now+interval+secrets.randbelow(interval//5+1)-interval//10
            if manual:
                data['notified'] = True
            elif scheduled and not paused:
                notice(data, now, prefs)
            write(path, data)
            if not local_only:
                remember(directory, 'check', data['status'], data['apps'], data['system_version'], now)
            if manual and not okay:
                print(CHECK_STATUS[data['status']])
                # Settings reads the system manifest on success. An unavailable
                # APT index must not hide a successfully verified OTA result.
                return int(system is None)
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
        now = int(time.time())
        old = read_summary(directory, now)
        info = load(directory/'check-result.json')
        restart = info.get('update_type') == 'major' or restart_pending(directory)
        if restart:
            version = info.get('version')
            write(directory/'pending-boot.json', {
                'boot': boot_id(),
                'version': version if isinstance(version, str) and VERSION.fullmatch(version) else '',
            })
        data = summary(old, now, '', None, None, restart)
        data['next_check'] = now+300
        write(path, data)
        remember(directory, 'system', 'pending' if restart else 'ok', system=info.get('version'))
    return check(directory,local_only=True)


def watch():
    # Polling is cheap: no subprocess until due, no retained GTK or APT cache.
    if Path('/run/live/medium').is_dir():
        return 0
    boot_seconds = float(Path('/proc/uptime').read_text().split()[0])
    time.sleep(max(0,120-boot_seconds)+secrets.randbelow(20))
    with exclusive(CACHEDIR,'watch.lock'):
        before = None
        while True:
            try:
                current = index_revision()
                if check(index_changed=current != before) != 2:
                    before = current
            except Exception as e:
                print('更新检查暂时不可用', type(e).__name__,flush=True)
            time.sleep(60)
