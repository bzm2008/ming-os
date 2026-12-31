"""Verify the actual Ming Shell Quit action on one exact offline QA image."""
import os
from pathlib import Path
import re
import sys
import time

FIELD = 'ecology_tray_quit'
BUILD = '2701-release-5669ed59e2f3-20261231T110035Z'
COMMIT = '5669ed59e2f33d0004cc076e3dfb1892e824be9c'
IMAGE = ('52952548523 ' + COMMIT + ' '
         '74a9bfc511672c4a1f457c110466296eb2d8fb400d71764c163d816ff2652d0a 1860415488')
NAMES = {'workbuddy': ('workbuddy',), 'feishu': ('飞书', 'feishu')}
PIN = {
    'workbuddy': ('workbuddy', '5.11.8', '916d1a8e08f33b0b6376d6fe99d30fe3e15ba680a03f7ebe50237ee8d7576a22',
                  '/opt/WorkBuddy/workbuddy'),
    'feishu': ('bytedance-feishu-stable', '8.4.23-0', '5212a8706d24c34fdf472850295a8e0d5a2f6843b46274905fbd896474bcbd46',
               '/opt/bytedance/feishu/feishu'),
}
STEPS = ('verified', 'center', 'expanded', 'menu', 'quit')
FAILURES = ('success', 'boundary', 'window', 'not-resident', 'identity', 'session', 'watcher',
            'registry', 'item', 'no-quit', 'changed', 'accessibility', 'center', 'expanded',
            'menu', 'quit', 'ambiguous', 'refused', 'timeout', 'residual', 'not-cleared', 'abnormal',
            'isolation', 'unavailable')
PREFIX = 'tray_quit_'
FLAGS = tuple(PREFIX + k for k in ('requested', 'identity', 'menu', 'clicked', 'registry_clear'))
COUNTS = tuple(PREFIX + k for k in ('remaining', 'samples', 'quiet_ms', 'reason'))
SHELL_DIR = Path('/usr/lib/ming-os/ming_shell')
SHELL = {'/usr/bin/ming-shell': 'desktop/shell/ming-shell'}
SHELL.update({str(SHELL_DIR / (k + '.py')): 'desktop/shell/ming_shell/' + k + '.py'
              for k in ('__init__', 'taskbar27', 'tray27', 'tray27_bus', 'tray27_gtk')})
TOOLS = ('ecology_tray_exit.py', 'tray_action.py', 'session_probe.py')


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def permitted(app, title, label, stats):
    """Intersect the installed Shell's action with same-brand, exact Quit."""
    if not (app in NAMES and isinstance(title, str) and title.strip().casefold() in NAMES[app]
            and isinstance(label, str) and label.isprintable() and 0 < len(label) <= 96
            and stats['state'] == 'eligible' and stats['recognized'] == stats['eligible'] == 1
            and stats['malformed'] == 0):
        return False
    label = re.sub(r'^_(?=[a-zA-Z])| *\([&_]?[qQxXoO]\)$', '', label).strip().casefold()
    brand = title.strip().casefold()
    return label in ('退出', '退出程序', '退出应用', 'quit', 'exit',
                     '退出' + brand, '退出 ' + brand, 'quit ' + brand, 'exit ' + brand)


def verified(data):
    """A new, independent report dimension, never a renderer or WM-close pass."""
    return (all(data.get(field) is True for field in FLAGS) and data.get('window_closed') is True
            and type(data.get('close_remaining')) is int and 0 < data['close_remaining'] < 512
            and all(type(data.get(field)) is int for field in COUNTS)
            and data['tray_quit_reason'] == 0 and data['tray_quit_remaining'] == 0
            and 3 <= data['tray_quit_samples'] <= 32 and 2000 <= data['tray_quit_quiet_ms'] <= 12000)


def scope(plan, build, phase):
    app = plan['app']
    require(plan.get(FIELD) is True and app in PIN and build == BUILD
            and phase in ('old', 'reopen', 'remove') and plan['legacy'] is False
            and not (plan.get('wps_protected_remove') or plan.get('wps_install_remove_only'))
            and plan['old'] == plan['new'], 'boundary')
    package, version, digest, _ = PIN[app]
    require((plan['package'], plan['old']['version'], plan['old']['sha256']) == (package, version, digest), 'boundary')


def trusted(path):
    return (path.is_file() and path.resolve() == path and path.stat().st_uid == 0
            and not path.stat().st_mode & 0o022)


class Quit:
    """Attach to one already-authenticated, package-owned visible PID."""

    def __init__(self, base, plan, owned, pid, pids):
        self.data, self.base, self.plan, self.owned, self.pid = base.data, base, plan, owned, pid
        self.data['tray_quit_requested'] = True
        _, _, _, self.main = PIN[plan['app']]
        require(base.phase in ('old', 'reopen') and all(trusted(base.ROOT / name) for name in TOOLS)
                and all(trusted(Path(path)) for path in SHELL) and Path(__file__) == base.ROOT / TOOLS[0]
                and pids.get(pid) == self.main and self.main in owned, 'identity')
        import tray_action
        import session_probe
        require(Path(tray_action.__file__) == base.ROOT / TOOLS[1]
                and Path(session_probe.__file__) == base.ROOT / TOOLS[2]
                and tuple(tray_action.STEPS) == STEPS, 'boundary')
        self.actions = tray_action
        self.valid_owners = session_probe._tray_owners
        self.born = tray_action._proc(pid)[0]
        self.tracked = {}
        tray_action._tree(self.tracked, pids)

    def run(self):
        base, plan, actions = self.base, self.plan, self.actions
        data = self.data
        result = dict(steps=[], registry_clear=False, remaining=None, clean_samples=0, quiet_ms=0)
        registry = session = None
        reason = 'unavailable'
        try:
            require(data.get('window_closed') is True, 'window')
            require(data.get('close_remaining', 0) > 0, 'not-resident')
            if plan['app'] == 'feishu':
                require(data.get('renderer_restricted') is True and data.get('renderer_count', 0) > 0
                        and data['renderer_count'] == data['filtered'] == data['no_new_privs'], 'isolation')
            sys.path.insert(0, str(SHELL_DIR.parent))
            try:
                from ming_shell import tray27, tray27_bus
            finally:
                sys.path.pop(0)
            require(Path(tray27.__file__) == SHELL_DIR / 'tray27.py'
                    and Path(tray27_bus.__file__) == SHELL_DIR / 'tray27_bus.py', 'boundary')
            session = base.owner['connect']()

            def isolated():
                require(set(os.listdir('/sys/class/net')) == {'lo'} and not base.owner['focused_agent']()
                        and base.owner['session'](session)[1] is False, 'session')

            def members():
                current = base.check['vendor_processes'](plan['app'])
                require(all(exe in self.owned for exe in current.values()), 'identity')
                return current

            def read():
                isolated()
                current = members()
                require(current.get(self.pid) == self.main and actions._proc(self.pid)[0] == self.born
                        and Path('/proc/%d/exe' % self.pid).samefile(self.main)
                        and not base.driver['window'](plan['app'], self.owned), 'changed')
                actions._tree(self.tracked, current)
                shell, entries = registry.watcher()
                require(self.valid_owners(entries, lambda s: registry.resolve(s)[1], current)
                        == ({self.pid}, 1), 'registry')
                data['tray_quit_identity'] = True
                snapshot = registry.snapshot(self.pid)
                require(snapshot[:2] == (shell, entries), 'changed')
                require(permitted(plan['app'], snapshot[3].name, snapshot[4].label,
                                  registry.menu_stats), 'no-quit')
                data['tray_quit_menu'] = True
                return snapshot

            isolated()
            deadline = time.monotonic() + 22
            registry = actions.Registry(tray27, tray27_bus, deadline)
            first = read()

            def validate():
                require(read() == first, 'changed')
                isolated()

            time.sleep(.3)
            validate()
            result['steps'].append('verified')
            actions._navigate(first, result, validate, deadline)
            require(tuple(result['steps']) == STEPS, 'changed')

            def sample():
                isolated()
                current = members()
                return max(len(current), actions._tree(self.tracked, current)), registry.cleared(first)

            observed = actions._observe(result, sample, min(deadline, time.monotonic() + 11))
            reason = 'success' if observed == actions.SUCCESS else observed
        except Exception as exc:
            if type(exc) in (RuntimeError, actions.Stop) and len(exc.args) == 1 and exc.args[0] in FAILURES[1:]:
                reason = exc.args[0]
        finally:
            for bus in (registry.bus if registry else None, session):
                if bus is not None:
                    try:
                        bus.close_sync(None)
                    except Exception:
                        reason = 'unavailable'
        data.update(tray_quit_clicked=tuple(result['steps']) == STEPS,
                    tray_quit_registry_clear=result['registry_clear'],
                    tray_quit_remaining=512 if result['remaining'] is None else result['remaining'],
                    tray_quit_samples=result['clean_samples'], tray_quit_quiet_ms=result['quiet_ms'],
                    tray_quit_reason=FAILURES.index(reason if reason in FAILURES else 'unavailable'))
