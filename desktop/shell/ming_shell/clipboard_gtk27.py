"""Ming 27 · 可选的会话剪贴板。只有明确开启以后才连接系统剪贴板。"""
import threading

from gi.repository import Gio, GLib, Gtk

from .clipboard27 import History, LIMIT, MAX_BYTES, plain_target
from .desktop import button, icon
from .menus27 import bind_dismiss, column, focus_window, present_overlay, text


def _read(clipboard, target, cancel, done):
    """异步读取一个明确的 MIME；最多读上限加一字节，超长时丢弃整条。"""
    data = bytearray()

    def chunk(stream, result):
        try:
            block = stream.read_bytes_finish(result).get_data()
            if not cancel.is_cancelled() and block:
                data.extend(block)
                if len(data) <= MAX_BYTES:
                    stream.read_bytes_async(MAX_BYTES + 1 - len(data), GLib.PRIORITY_DEFAULT,
                                            cancel, chunk)
                    return
            if not cancel.is_cancelled() and not block:
                done(data)
        except GLib.Error:
            pass
        stream.close_async(GLib.PRIORITY_DEFAULT, None, None)

    def opened(source, result):
        try:
            stream, actual = source.read_finish(result)
            if stream and not cancel.is_cancelled() and actual == target:
                stream.read_bytes_async(MAX_BYTES + 1, GLib.PRIORITY_DEFAULT, cancel, chunk)
            elif stream:
                stream.close_async(GLib.PRIORITY_DEFAULT, None, None)
        except GLib.Error:
            pass

    clipboard.read_async([target], GLib.PRIORITY_DEFAULT, cancel, opened)


class ClipboardPanel:
    def __init__(self, status):
        self.status = status
        self.history = History()
        self.clipboard = self.listener = self.cancel = self.timeout = None
        self.checking = False
        self.pending = {}
        self.window = Gtk.Window(title="Ming 剪贴板历史")
        self.window.add_css_class("ming27")
        self.window.add_css_class("power-veil")
        self.panel = column(16, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        self.panel.add_css_class("power-panel")
        self.window.set_child(self.panel)
        bind_dismiss(self.window, self.panel, self.close)
        header = Gtk.Box(spacing=12)
        header.append(icon("app-note", 34))
        header.append(text("剪贴板历史", "heading", xalign=0, hexpand=True))
        header.append(text("Super + V", "muted"))
        self.back = button(Gtk.Image.new_from_icon_name("window-close-symbolic"),
                           "收起　Esc", self.close)
        self.back.set_size_request(34, 34)
        header.append(self.back)
        self.panel.append(header)
        self.body = column(14)
        self.panel.append(self.body)

    def _unlocked(self, key, callback):
        # 已有会话轮询有时间间隔。显示历史、开启和每次新复制都额外核对锁屏，
        # 只允许一个在途探测，不阻塞 GTK，也不为快速连续复制堆积线程。
        self.pending[key] = callback
        if self.checking:
            return
        self.checking = True

        def probe():
            ok = self.status.collector.session.probe().get("reachable") is True
            GLib.idle_add(self._checked, ok)

        threading.Thread(target=probe, daemon=True).start()

    def _checked(self, ok):
        self.checking = False
        pending, self.pending = self.pending, {}
        if self.status.stopped:
            return False
        if self.status.owner.application.shell_state.locked or not ok:
            if "enable" in pending and self.window.get_visible():
                self.error.set_visible(True)
            else:
                self.reset()
        else:
            for callback in pending.values():
                callback()
        return False

    def toggle(self):
        if self.window.get_visible() or "open" in self.pending:
            self.close()
            return
        if self.history.enabled:
            self._unlocked("open", self._show)
        else:
            self._show()

    def _show(self):
        owner = self.status.owner
        if owner.overview:
            owner.overview.close()
        if owner.application.launcher and owner.application.launcher.visible:
            owner.application.launcher.hide()
        for popover in owner._popovers():
            popover.popdown()
        self.status.close_power()
        width = owner.monitor[2]
        self.panel.set_size_request(min(410, width - 106), -1)
        (self.window.add_css_class if width < 540 else self.window.remove_css_class)("compact")
        self._render()
        present_overlay(self.window)
        self.back.grab_focus()

    def _empty_body(self):
        while self.body.get_first_child():
            self.body.remove(self.body.get_first_child())

    def _render(self):
        self._empty_body()
        if not self.history.enabled:
            self.body.append(text("只在本次登录中开启", "section", xalign=0))
            self._hint(f"开启后，仅在内存保留最近 {LIMIT} 条新复制的短纯文本。不保存到磁盘，不上传。")
            self._hint("会跳过标为敏感的内容，但无法识别所有密码和验证码。复制隐私内容前，请先停用。")
            self.error = text("无法确认会话已解锁，请稍后重试。", "muted", visible=False)
            self.body.append(self.error)
            self.enable = self._action("开启历史", lambda: self._unlocked("enable", self._enable))
            self.enable.add_css_class("on")
            self.body.append(self.enable)
            return
        self._hint("点选一条复制回剪贴板，再自行粘贴。清空历史会保留当前剪贴板内容。")
        if self.history.items:
            rows = column(6)
            scroll = Gtk.ScrolledWindow(propagate_natural_height=True)
            scroll.set_max_content_height(min(318, max(100, self.status.owner.monitor[3] - 330)))
            scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            for index, value in enumerate(self.history.items):
                row = Gtk.Box(spacing=10, margin_start=12, margin_end=12)
                preview = text(" ".join(value.split()), xalign=0, hexpand=True, ellipsize=3)
                preview.set_max_width_chars(26)
                row.append(preview)
                row.append(Gtk.Image.new_from_icon_name("edit-copy-symbolic"))
                item = button(row, "复制到剪贴板", lambda i=index: self._copy(i))
                item.add_css_class("tile")
                rows.append(item)
            scroll.set_child(rows)
            self.body.append(scroll)
        else:
            self.body.append(text("暂无记录，试试复制一段纯文本", "muted", height_request=78))
        actions = Gtk.Box(spacing=10, homogeneous=True)
        self.clear = self._action("清空历史", self._clear)
        self.clear.set_sensitive(bool(self.history.items or self.cancel or "read" in self.pending))
        actions.append(self.clear)
        self.disable = self._action("停用并清空", self._disable)
        actions.append(self.disable)
        self.body.append(actions)

    def _hint(self, value):
        hint = text(value, "power-hint", xalign=0, wrap=True, wrap_mode=2)
        hint.set_max_width_chars(30)
        self.body.append(hint)

    @staticmethod
    def _action(label, callback):
        widget = Gtk.Button(label=label)
        widget.add_css_class("tile")
        widget.connect("clicked", lambda _: callback())
        return widget

    def _enable(self):
        if self.history.enabled or not self.window.get_visible():
            return
        self.clipboard = self.window.get_clipboard()
        self.listener = self.clipboard.connect("changed", self._changed)
        self.history.enabled = True
        self._render()

    def _changed(self, clipboard):
        self._cancel()
        generation = self.history.changed()
        if not self.history.enabled or clipboard.is_local():
            return
        target = plain_target(clipboard.get_formats().get_mime_types())
        if target:
            self._unlocked("read", lambda: self._start(generation, target))

    def _start(self, generation, target):
        if generation != self.history.generation or not self.history.enabled:
            return
        if plain_target(self.clipboard.get_formats().get_mime_types()) != target:
            return
        self.cancel = Gio.Cancellable()
        self.timeout = GLib.timeout_add(2500, self._expired)
        _read(self.clipboard, target, self.cancel, lambda data: self._received(generation, data))

    def _received(self, generation, data):
        if generation == self.history.generation:
            self._cancel()
            if self.history.accept(generation, data) and self.window.get_visible():
                self._render()

    def _expired(self):
        self.timeout = None
        self._cancel()
        return False

    def _cancel(self):
        self.pending.pop("read", None)
        if self.timeout:
            GLib.source_remove(self.timeout)
            self.timeout = None
        if self.cancel:
            self.cancel.cancel()
            self.cancel = None

    def _copy(self, index):
        if self.history.enabled and index < len(self.history.items):
            self.clipboard.set(self.history.items[index])
            self.close()

    def _clear(self):
        self._cancel()
        self.history.clear()
        self._render()

    def _disable(self):
        self.pending.clear()
        self._cancel()
        self.history.disable()
        if self.listener:
            self.clipboard.disconnect(self.listener)
            self.listener = self.clipboard = None
        if self.window.get_visible():
            self._render()

    def close(self):
        self.pending.pop("open", None)
        self.pending.pop("enable", None)
        if self.window.get_mapped():
            focus_window(self.window, restore=True)
        self.window.set_visible(False)
        self._empty_body()

    def reset(self):
        self.close()
        self._disable()

    def stop(self):
        self.reset()
        self.window.destroy()
