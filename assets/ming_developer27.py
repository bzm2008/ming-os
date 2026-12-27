"""Unprivileged Settings controls. Only the system service may authorize an operation."""
from functools import lru_cache
import math
import time


SERVICE = "org.mingos.Developer1"
PATH = "/org/mingos/Developer1"
PREFERENCE = "appearance.developer_visible"
ACTIONS = {
    "restart-bluetooth": ("重启蓝牙服务", "蓝牙鼠标、键盘和耳机可能断开。请先准备其他输入方式。",
                          {"restarted": "蓝牙服务已重启。需要时请重新连接设备。"}),
    "restart-print": ("重启打印服务", "正在打印的任务可能中断。请先确认打印队列。",
                      {"restarted": "打印服务已重启。请检查打印队列。"}),
    "verify-firewall": ("检查防火墙", "只检查本机防火墙状态，不修改规则。",
                        {"verified": "本次防火墙状态检查通过。",
                         "limited": "未能确认防火墙防护完整，请检查安全设置。"}),
}
OPEN_NOTICE = ("只显示高级工具，高风险操作仍需逐次认证。重启服务可能中断设备连接或打印。"
               "日常更新、联网和安装应用不需要开启。\n\n"
               "本次解锁最长 15 分钟。锁屏、退出设置、注销或重启后均需重新解锁。")
UNAVAILABLE = "连接已结束或解锁已过期。请在本机重新解锁。"
DENIED = "未能完成身份确认。请检查本机登录状态，稍后再试。"
UNKNOWN = "未确认操作结果。请先检查服务状态，再重新解锁。"


class _Connection:
    """A new unique system-bus sender for each intent. No session bus or shell."""

    def __init__(self):
        from gi.repository import Gio, GLib
        self.gio, self.glib = Gio, GLib
        self.cancel = Gio.Cancellable()
        self.bus = self.proxy = None
        self.owner = None
        self.handlers = []

    def _watch(self, obj, name, callback):
        self.handlers.append((obj, obj.connect(name, callback)))

    def open(self, done, lost):
        gio = self.gio

        def owner_changed(proxy, _property):
            current = proxy.get_name_owner()
            if not current or (self.owner and current != self.owner):
                lost()
            else:
                self.owner = current

        def signal(_proxy, sender, name, _params):
            if name == "Closed" and sender == self.owner:
                lost()

        def ready(_source, result, *_):
            try:
                proxy = gio.DBusProxy.new_finish(result)
                if self.cancel.is_cancelled():
                    return
                self.proxy = proxy
                self.owner = proxy.get_name_owner()
                self._watch(proxy, "notify::g-name-owner", owner_changed)
                self._watch(proxy, "g-signal", signal)
                self._call("Open", None, "(u)", done)
            except self.glib.Error:
                done(None)

        def connected(_source, result, *_):
            try:
                bus = gio.DBusConnection.new_for_address_finish(result)
                bus.set_exit_on_close(False)
                if self.cancel.is_cancelled():
                    bus.close(None, None)
                    return
                self.bus = bus
                self._watch(bus, "closed", lambda *_: lost())
                gio.DBusProxy.new(bus, gio.DBusProxyFlags.DO_NOT_LOAD_PROPERTIES,
                                  None, SERVICE, PATH, SERVICE, self.cancel, ready)
            except self.glib.Error:
                done(None)

        # Debian's local system socket. Never use an address supplied by a
        # desktop process or share a sender with another Settings page.
        flags = gio.DBusConnectionFlags
        gio.DBusConnection.new_for_address(
            "unix:path=/run/dbus/system_bus_socket",
            flags.AUTHENTICATION_CLIENT | flags.MESSAGE_BUS_CONNECTION,
            None, self.cancel, connected)

    def _call(self, method, parameters, signature, done):
        def reply(proxy, result, *_):
            value = None
            try:
                response = proxy.call_finish(result)
                if (not self.cancel.is_cancelled() and self.owner and proxy.get_name_owner() == self.owner
                        and response.get_type_string() == signature):
                    value, = response.unpack()
            except self.glib.Error:
                pass
            if not self.cancel.is_cancelled():
                done(value)

        try:
            self.proxy.call(method, parameters, self.gio.DBusCallFlags.ALLOW_INTERACTIVE_AUTHORIZATION,
                            80000, self.cancel, reply)
        except self.glib.Error:
            done(None)

    def run(self, action, done):
        if action not in ACTIONS or not self.owner or self.proxy.get_name_owner() != self.owner:
            done(None)
            return
        self._call("Run", self.glib.Variant("(s)", (action,)), "(s)", done)

    def close(self):
        if self.cancel.is_cancelled():
            return
        self.cancel.cancel()
        for obj, handle in self.handlers:
            obj.disconnect(handle)
        self.handlers.clear()
        bus, proxy = self.bus, self.proxy
        self.bus = self.proxy = None
        if bus is None or bus.is_closed():
            return

        def disconnect(*_):
            if not bus.is_closed():
                bus.close(None, None)

        # A cancelled client callback alone cannot revoke a service-side
        # request. Close has no credentials, no interactive flag and no retry.
        if proxy is not None and (not self.owner or proxy.get_name_owner() == self.owner):
            try:
                proxy.call("Close", None, self.gio.DBusCallFlags.NO_AUTO_START, 2500, None, disconnect)
                return
            except self.glib.Error:
                pass
        disconnect()


def _elapsed():
    if hasattr(time, "CLOCK_BOOTTIME"):
        return time.clock_gettime(time.CLOCK_BOOTTIME)
    return time.monotonic()


class _Session:
    """Main-context state only. Timers and flags here only govern presentation."""

    def __init__(self, owner, changed, factory=None, clock=_elapsed):
        self.owner, self.changed = owner, changed
        self.factory, self.clock = factory or _Connection, clock
        self.link = self.pending = None
        self.expires = self.wait_until = 0
        self.alive = True
        self.visible = self.loaded = self.saving = False
        self.notice = ""

    def load(self):
        def loaded(value):
            if self.alive:
                self.loaded = type(value) is bool
                self.visible = value is True
                self.changed()

        self.owner.backend_get_async(PREFERENCE, False, loaded)

    def save(self, requested):
        if (not self.alive or self.saving or not self.loaded or type(requested) is not bool
                or self.visible == requested or (requested and not self.remaining())):
            return
        self.saving = True
        self.changed()

        def saved(ok, _result):
            if self.alive:
                self.saving = False
                if ok is True:
                    self.visible = requested
                self.changed()

        self.owner.backend_set_async(PREFERENCE, requested, on_complete=saved)

    def remaining(self):
        return max(0, math.ceil(self.expires - self.clock())) if self.expires else 0

    def tick(self):
        if self.link is None:
            return
        if self.expires and not self.remaining():
            self.stop(UNAVAILABLE)
        elif self.pending and self.clock() >= self.wait_until:
            self.stop(DENIED if self.pending == "open" else UNKNOWN)

    def open(self):
        # Called only by the affirmative response to the risk notice.
        if not self.alive or self.link is not None:
            return
        self.link = link = self.factory()
        self.pending = "open"
        self.wait_until = self.clock() + 90
        self.notice = ""
        self.changed()

        def lost():
            if self.link is link:
                self.stop(UNAVAILABLE)

        def opened(seconds):
            self.tick()
            if self.link is not link or self.pending != "open":
                return
            if type(seconds) is not int or not 0 < seconds <= 900:
                self.stop(DENIED)
                return
            self.pending = None
            self.expires = self.clock() + seconds
            self.changed()

        link.open(opened, lost)

    def run(self, link, action, confirmed=False):
        self.tick()
        if (not self.alive or self.link is not link or not self.remaining() or self.pending
                or action not in ACTIONS or (action != "verify-firewall" and confirmed is not True)):
            return
        self.pending = action
        self.wait_until = self.clock() + 85
        self.changed()

        def completed(result):
            self.tick()
            if self.link is not link or self.pending != action:
                return
            messages = ACTIONS[action][2]
            if not isinstance(result, str) or result not in messages:
                self.stop(UNKNOWN)
                return
            self.pending = None
            self.changed()
            self.owner.toast(messages[result], "warning" if result == "limited" else "info")

        link.run(action, completed)

    def stop(self, notice=""):
        old, self.link = self.link, None
        self.pending = None
        self.expires = self.wait_until = 0
        self.notice = notice
        if old is not None:
            old.close()
        if self.alive:
            self.changed()

    def shutdown(self):
        self.alive = False
        self.stop()
        self.owner = self.changed = None


def build_panel(owner):
    """Return an embeddable panel. The host calls shutdown() when Settings exits."""
    return _panel_type()(owner)


@lru_cache(maxsize=1)
def _panel_type():
    # Register one GType, without capturing a Settings window in a class closure.
    from gi.repository import Adw, GLib, Gtk

    class Panel(Gtk.Box):
        def __init__(self, owner):
            super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=12)
            self.timer = self.dialog = None
            self.updating = self.had_link = False
            self.session = _Session(owner, self.render)
            mode = Adw.PreferencesGroup(title="开发者模式",
                                        description="只显示高级工具，不授予永久管理员权限。日常使用无需开启。")
            self.append(mode)
            self.summary = Adw.ActionRow(title="已关闭")
            mode.add(self.summary)
            self.control = Gtk.Button(label="开启", valign=Gtk.Align.CENTER)
            self.control.connect("clicked", self.toggle)
            self.summary.add_suffix(self.control)
            self.remember = Adw.SwitchRow(title="以后始终显示入口",
                                          subtitle="只保留工具列表。下次仍要解锁，每项操作仍需单独认证。")
            self.remember.connect("notify::active", self.preference)
            mode.add(self.remember)
            self.tools = Adw.PreferencesGroup(title="高级工具",
                                             description="每项操作均需系统确认身份。关闭后，已开始的服务重启仍会完成。")
            self.append(self.tools)
            for action, (title, subtitle, _) in ACTIONS.items():
                row = Adw.ActionRow(title=title, subtitle=subtitle, activatable=True)
                row.add_suffix(Gtk.Image.new_from_icon_name("go-next-symbolic"))
                row.connect("activated", self.request, action)
                self.tools.add(row)
            self.render()
            self.session.load()

        def preference(self, row, *_):
            if not self.updating:
                self.session.save(row.get_active())

        def render(self):
            session = self.session
            seconds = session.remaining()
            if session.pending == "open":
                title, detail, label = "正在解锁", "请在系统提示中确认身份，可随时取消。", "取消"
            elif session.pending:
                title, detail, label = "正在等待确认或执行", "关闭会取消尚未开始的请求。", "关闭"
            elif seconds:
                title, label = "本次已解锁", "关闭"
                detail = "剩余 %d 分 %02d 秒。锁屏或退出设置后自动关闭。" % divmod(seconds, 60)
            else:
                title = "入口已显示，尚未解锁" if session.visible else "已关闭"
                detail = session.notice or "仅本次会话，最长 15 分钟。操作时需逐次认证。"
                label = "解锁" if session.visible else "开启"
            self.summary.set_title(title)
            self.summary.set_subtitle(detail)
            self.control.set_label(label)
            self.tools.set_visible(bool(seconds or session.visible))
            self.tools.set_sensitive(bool(seconds and not session.pending))
            self.updating = True
            self.remember.set_visible(bool(seconds or session.visible or session.saving))
            self.remember.set_sensitive(session.loaded and not session.saving and not session.pending)
            if not session.saving:
                self.remember.set_active(session.visible)
            self.updating = False
            if session.link is not None and self.timer is None:
                self.timer = GLib.timeout_add_seconds(1, self.tick)
            if session.link is None and self.had_link:
                self.dismiss()
            self.had_link = session.link is not None

        def tick(self):
            self.session.tick()
            if self.session.link is None:
                self.timer = None
                return GLib.SOURCE_REMOVE
            if not self.session.pending:
                self.render()
            return GLib.SOURCE_CONTINUE

        def confirm(self, title, body, label, callback):
            if self.dialog is not None or not self.session.alive:
                return
            dialog = Adw.MessageDialog(transient_for=self.session.owner, destroy_with_parent=True,
                                       heading=title, body=body)
            self.dialog = dialog
            dialog.add_response("cancel", "取消")
            dialog.add_response("accept", label)
            dialog.set_close_response("cancel")
            dialog.set_default_response("cancel")
            dialog.set_response_appearance("accept", Adw.ResponseAppearance.DESTRUCTIVE)

            def response(source, choice):
                if self.dialog is not source:
                    return
                self.dialog = None
                if choice == "accept" and self.session.alive:
                    callback()

            dialog.connect("response", response)
            dialog.present()

        def dismiss(self):
            dialog, self.dialog = self.dialog, None
            if dialog is not None:
                dialog.close()

        def toggle(self, _button):
            if self.session.link is not None:
                self.session.stop()
            else:
                self.confirm("解锁开发者模式？", OPEN_NOTICE, "确认并解锁", self.session.open)

        def request(self, _row, action):
            link = self.session.link
            if not self.session.remaining() or self.session.pending:
                return
            if action == "verify-firewall":
                self.session.run(link, action)
            else:
                title, subtitle, _ = ACTIONS[action]
                self.confirm(title + "？", subtitle + " 确认后仍须验证身份。", "确认重启",
                             lambda: self.session.run(link, action, confirmed=True))

        def shutdown(self):
            self.session.shutdown()
            self.dismiss()
            if self.timer is not None:
                GLib.source_remove(self.timer)
                self.timer = None

    return Panel
