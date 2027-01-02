"""Actual notification policy in an offline, installed Ming 27.0.2 QA session.

Uses the public notification protocol, accessible control-center widgets, and
logind's normal lock request. No unlock, credential entry, settings-file edit,
shell replacement, or private shell API. Run as the last desktop probe.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import secrets
import subprocess
import sys
import time


# The host copies the existing notification probe as notify.py into this
# root-owned lab directory. Reuse its verified service ownership and action
# helpers without running its independent acceptance or changing its report.
probe_file = Path(__file__).with_name('notify.py' if Path(__file__).name == 'notify_policy.py' else 'installed.py')
OLD = runpy.run_path(str(probe_file))
require = OLD['require']
owner = OLD['owner']
press = OLD['press']


def await_value(check, timeout=7):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(.15)
    raise RuntimeError('observation timed out')


class Desktop:
    def __init__(self):
        import dbus
        from Xlib import X, error
        from Xlib.display import Display
        from PIL import Image
        self.dbus, self.X, self.error, self.Image = dbus, X, error, Image
        self.display = Display()
        self.root = self.display.screen().root
        geo = self.root.get_geometry()
        require((geo.width, geo.height, geo.depth) == (1280, 800, 24), 'unexpected screen')
        self.session = dbus.SessionBus()
        self.peer = self.session.get_name_owner('org.freedesktop.Notifications')
        self.pid = owner(self.session, self.peer)
        args = Path('/proc', str(self.pid), 'cmdline').read_bytes().split(b'\0')
        require(b'/usr/bin/ming-shell' in args[:3], 'wrong notification service')
        self.notifications = dbus.Interface(self.session.get_object(self.peer, '/org/freedesktop/Notifications'),
                                            'org.freedesktop.Notifications')
        a11y = self.session.get_object('org.a11y.Bus', '/org/a11y/bus', introspect=False)
        address = a11y.GetAddress(dbus_interface='org.a11y.Bus', timeout=2)
        self.spi = dbus.bus.BusConnection(address)
        self.history = Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state') / 'ming/notifications.jsonl'
        self.token = secrets.token_hex(4)
        self.app = '通知策略验收'
        self.icon = 'document-open-symbolic'
        self.audit = []
        self.title_atom = self.display.intern_atom('_NET_WM_NAME')
        self.pid_atom = self.display.intern_atom('_NET_WM_PID')
        # Subscribe before policy sends. A very short-lived popup could be
        # gone before history persistence or the next screenshot.
        self.root.change_attributes(event_mask=self.X.SubstructureNotifyMask)
        self.display.sync()

    def screenshot(self, out, name):
        data = self.root.get_image(0, 0, 1280, 800, self.X.ZPixmap, 0xffffffff)
        image = self.Image.frombytes('RGB', (1280, 800), data.data, 'raw', 'BGRX')
        image.save(out / name)
        return image

    def bubbles(self):
        result = []
        for window in self.root.query_tree().children:
            try:
                title = window.get_full_property(self.title_atom, self.X.AnyPropertyType)
                pid = window.get_full_property(self.pid_atom, self.X.AnyPropertyType)
                if (title and bytes(title.value) == 'Ming 通知'.encode()
                        and pid and pid.value[0] == self.pid
                        and window.get_attributes().map_state == self.X.IsViewable):
                    result.append(window.id)
            except self.error.BadWindow:
                continue
        return result

    def summary(self, label):
        return label + ' ' + self.token

    def send(self, label, urgency=1, action=None):
        hints = self.dbus.Dictionary({'urgency': self.dbus.Byte(urgency)}, signature='sv')
        actions = self.dbus.Array(['verified', action] if action else [], signature='s')
        ident = int(self.notifications.Notify(self.app, self.dbus.UInt32(0), self.icon,
                                             self.summary(label), '一次性虚拟机 · 合成文档', actions,
                                             hints, self.dbus.Int32(45000), timeout=3))
        require(ident > 0 and self.session.get_name_owner('org.freedesktop.Notifications') == self.peer,
                'notification call rejected or service replaced')
        return ident

    def record(self, ident, label, unread=None, reason=None):
        def find():
            if not self.history.is_file():
                return None
            require(not self.history.is_symlink() and self.history.stat().st_mode & 0o777 == 0o600,
                    'history privacy')
            for line in self.history.read_bytes().splitlines():
                if self.token.encode() not in line:
                    continue
                item = json.loads(line)
                if item.get('id') == ident and item.get('summary') == self.summary(label):
                    require(item['app_name'] == self.app and item['app_icon'] == self.icon,
                            'wrong application or icon')
                    if unread is not None and item['unread'] is not unread:
                        continue
                    if reason is not None and item['closed_reason'] != reason:
                        continue
                    return item
            return None
        return await_value(find)

    def object(self, pair):
        return self.spi.get_object(*pair, introspect=False)

    def children(self, pair):
        return self.object(pair).GetChildren(dbus_interface='org.a11y.atspi.Accessible', timeout=2)

    def prop(self, pair, name):
        return str(self.object(pair).Get('org.a11y.atspi.Accessible', name,
                    dbus_interface='org.freedesktop.DBus.Properties', timeout=2))

    def visible(self, pair):
        import pyatspi
        states = self.object(pair).GetState(dbus_interface='org.a11y.atspi.Accessible', timeout=2)
        return all(int(states[int(state) // 32]) & (1 << (int(state) % 32))
                   for state in (pyatspi.STATE_VISIBLE, pyatspi.STATE_SHOWING))

    def nodes(self):
        root = ('org.a11y.atspi.Registry', '/org/a11y/atspi/accessible/root')
        for app in self.children(root):
            try:
                if owner(self.spi, app[0]) != self.pid:
                    continue
            except self.dbus.DBusException:
                continue
            pending = [frame for frame in self.children(app) if self.prop(frame, 'Name') != 'Ming 通知']
            for _ in range(700):
                if not pending:
                    break
                pair = pending.pop()
                require(pair[0] == app[0], 'foreign accessible')
                obj = self.object(pair)
                role = str(obj.GetRoleName(dbus_interface='org.a11y.atspi.Accessible', timeout=2))
                if role in ('password text', 'entry', 'text'):
                    continue
                if self.visible(pair):
                    yield pair, role, self.prop(pair, 'Name'), self.prop(pair, 'Description')
                pending.extend(self.children(pair))
            require(not pending, 'accessibility traversal limit')

    def labels(self, *names):
        seen = {name for _, _, name, _ in self.nodes()}
        return all(value in seen for value in names)

    def button(self, title):
        def find():
            choices = [pair for pair, role, name, description in self.nodes()
                       if role in ('button', 'push button') and
                       (title in (name, description) or name.startswith(title + ' ') or
                        (title == '控制中心' and (description.endswith(' · 控制中心') or name.endswith(' · 控制中心'))))]
            require(len(choices) <= 1, 'ambiguous control')
            return choices[0] if choices else None
        pair = await_value(find)
        require(owner(self.spi, pair[0]) == self.pid, 'changed control owner')
        return self.object(pair)

    def dismiss(self):
        # Escape dismisses the verified shell popover only; no credential/input
        # field is focused. An XTEST key event stays inside this QEMU display.
        from Xlib import XK
        from Xlib.ext import xtest
        code = self.display.keysym_to_keycode(XK.string_to_keysym('Escape'))
        require(code != 0, 'no Escape key')
        xtest.fake_input(self.display, self.X.KeyPress, code)
        xtest.fake_input(self.display, self.X.KeyRelease, code)
        self.display.sync()
        time.sleep(.5)

    def toggle_dnd(self, expected, target, out=None):
        press(self.button('控制中心'), self.pid, self.audit)
        await_value(lambda: self.labels('勿扰模式', expected))
        press(self.button('勿扰模式'), self.pid, self.audit)
        await_value(lambda: self.labels('勿扰模式', target))
        if out is not None:
            self.screenshot(out, 'dnd-control.png')
        self.dismiss()
        await_value(lambda: not self.labels('勿扰模式'))

    def new_maps(self):
        self.display.sync()
        count = 0
        while self.display.pending_events():
            event = self.display.next_event()
            if event.type == self.X.MapNotify:
                count += 1
        return count

    def quiet(self, samples, check=None):
        for _ in range(samples):
            require(self.new_maps() == 0 and not self.bubbles(), 'new visible surface or notification exposed')
            if check:
                require(check(), 'lock changed during notification')
            time.sleep(.2)
        require(self.new_maps() == 0 and not self.bubbles(), 'late visible surface or notification exposed')

    def session_object(self):
        system = self.dbus.SystemBus()
        manager = system.get_object('org.freedesktop.login1', '/org/freedesktop/login1')
        path = manager.GetSessionByPID(self.dbus.UInt32(os.getpid()),
                                       dbus_interface='org.freedesktop.login1.Manager', timeout=3)
        return system.get_object('org.freedesktop.login1', path)

    def locked(self, obj):
        values = obj.GetAll('org.freedesktop.login1.Session',
                            dbus_interface='org.freedesktop.DBus.Properties', timeout=2)
        require(values['User'][0] == 1000 and values['Type'] == 'x11' and values['Active']
                and not values['Remote'] and values['Class'] == 'user', 'wrong logind session')
        return bool(values['LockedHint'])

    def lock_visible(self, obj):
        if not self.locked(obj):
            return False
        if subprocess.run(['/usr/bin/pgrep', '-u', '1000', '-x', 'ming-lock'],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2).returncode:
            return False
        focus = self.display.get_input_focus().focus
        # During the handoff, X may return PointerRoot or the root
        # itself. Neither is the locker. Never dereference a null parent
        # or start sending test events before the actual lock is visible.
        if not hasattr(focus, 'get_geometry') or getattr(focus,'id',None) == self.root.id:
            return False
        try:
            geo = focus.get_geometry()
            attrs = focus.get_attributes()
            parent = focus.query_tree().parent
            return (getattr(parent, 'id', None) == self.root.id and attrs.override_redirect
                    and attrs.map_state == self.X.IsViewable
                    and (geo.x, geo.y, geo.width, geo.height) == (0, 0, 1280, 800))
        except self.error.BadWindow:
            return False


def exercise(out, report):
    desk = Desktop()
    dnd_on = False
    try:
        await_value(lambda: not desk.bubbles(), timeout=10)
        ident = desk.send('普通通知基线')
        await_value(lambda: desk.bubbles())
        desk.record(ident, '普通通知基线', unread=True)
        desk.screenshot(out, 'dnd-baseline.png')
        report['normal_popup_seen'] = True
        desk.notifications.CloseNotification(desk.dbus.UInt32(ident), timeout=2)
        desk.record(ident, '普通通知基线', reason=3)
        await_value(lambda: not desk.bubbles())
        dnd_on = True
        desk.toggle_dnd('已关闭', '已开启', out)
        report['dnd_enabled_by_ui'] = True
        token_action = '确认勿扰提醒 ' + desk.token
        desk.new_maps()  # discard the earlier, intentionally visible control surfaces
        quiet = desk.send('勿扰普通通知', action=token_action)
        desk.record(quiet, '勿扰普通通知', unread=True)
        desk.quiet(15)
        report.update(dnd_hidden_samples=15, dnd_unexpected_maps=0)
        press(OLD['select'](desk.spi, desk.pid, True, token_action), desk.pid, desk.audit)
        await_value(lambda: desk.labels('勿扰已开启，普通通知仅保留在此处', desk.app))
        target = OLD['select'](desk.spi, desk.pid, False, token_action)
        desk.screenshot(out, 'dnd-history.png')
        press(target, desk.pid, desk.audit)
        desk.record(quiet, '勿扰普通通知', unread=False, reason=2)
        report.update(dnd_history_seen=True, dnd_history_action_closed=True, app_icon_readback=True)
        desk.toggle_dnd('已开启', '已关闭')
        dnd_on = False
        report['dnd_disabled_by_ui'] = True
        restored = desk.send('勿扰关闭后的通知')
        await_value(lambda: desk.bubbles())
        desk.record(restored, '勿扰关闭后的通知', unread=True)
        desk.screenshot(out, 'dnd-restored.png')
        report['normal_popup_restored'] = True
        report['dnd_accepted'] = True

        # Leave the actual notification visible and request the standard lock.
        # Never unlock or send keys from this probe. The host acquires evidence
        # after normal logind shutdown, or verifies an empty lock before using
        # its existing disposable password path in case poweroff is declined.
        session = desk.session_object()
        require(not desk.locked(session), 'already locked')
        session.Lock(dbus_interface='org.freedesktop.login1.Session', timeout=3)
        await_value(lambda: desk.lock_visible(session), timeout=15)
        await_value(lambda: not desk.bubbles())
        time.sleep(.7)
        before = desk.screenshot(out, 'locked-before.png')
        desk.new_maps()  # lock's own full-screen window is now fully visible
        report['native_lock_observed'] = True
        normal = desk.send('锁屏普通隐私', urgency=1)
        critical = desk.send('锁屏紧急隐私', urgency=2)
        desk.record(normal, '锁屏普通隐私', unread=True)
        desk.record(critical, '锁屏紧急隐私', unread=True)
        desk.quiet(15, lambda: desk.lock_visible(session))
        after = desk.screenshot(out, 'locked-after.png')
        # The notification region must remain unchanged (clock updates in the
        # middle of the screen are irrelevant). Whole images are also checked
        # independently for the real empty lock surface by the host.
        require(before.crop((920, 0, 1280, 720)).tobytes() ==
                after.crop((920, 0, 1280, 720)).tobytes(), 'locked pixels changed')
        report.update(lock_hidden_samples=15, lock_unexpected_maps=0, lock_history_normal=True, lock_history_critical=True,
                      lock_region_unchanged=True, lock_accepted=True)
    finally:
        # Restore the ordinary setting if an earlier UI phase failed. Never
        # attempt accessible desktop interaction after the lock request.
        if dnd_on:
            try:
                desk.toggle_dnd('已开启', '已关闭')
            except Exception:
                pass
        (out / 'action-diagnostic.json').write_text(json.dumps(desk.audit, indent=2) + '\n')
        desk.display.close()


def main(sha, out):
    OLD['check_guest']()
    require(sys.flags.isolated and re.fullmatch('[a-f0-9]{40}', sha)
            and Path('/sys/class/dmi/id/product_name').read_text().strip() == 'Ming2702QA'
            and Path('/sys/class/dmi/id/product_version').read_text().strip() == 'desktop'
            and json.loads(Path('/etc/ming-os-build.json').read_bytes())['source_commit'] == sha,
            'wrong isolated candidate')
    out.mkdir(mode=0o700)
    report = dict(source_commit=sha, dnd_accepted=False, lock_accepted=False)
    try:
        exercise(out, report)
    finally:
        report['files'] = {path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                           for path in out.glob('*.png') if path.is_file() and not path.is_symlink()}
        (out / 'result.json').write_text(json.dumps(report, indent=2))


if __name__ == '__main__':
    main(sys.argv[1], Path(sys.argv[2]))
