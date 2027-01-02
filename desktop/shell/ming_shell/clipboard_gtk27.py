"""Ming 27 · 可选的会话剪贴板。只有明确开启以后才连接系统剪贴板。"""
import select
import threading
import time

from gi.repository import Gdk, Gio, GLib, Gtk

from .clipboard27 import (Attachment, History, LIMIT, MAX_PINNED, PNG, URI,
                          byte_limit, choose_target, matches_raw_targets, preview)
from .desktop import button, icon
from .menus27 import bind_dismiss, column, focus_window, present_overlay, text


def _raw_targets_safe(target):
    """Ask only for TARGETS, never PRIMARY or payloads. Run off the GTK thread."""
    connection = None
    try:
        from Xlib import X, Xatom, display
        connection = display.Display()
        clipboard = connection.intern_atom("CLIPBOARD")
        targets = connection.intern_atom("TARGETS")
        prop = connection.intern_atom("_MING_CLIPBOARD_FORMATS")
        owner = connection.get_selection_owner(clipboard)
        if not owner:
            return False
        window = connection.screen().root.create_window(
            0, 0, 1, 1, 0, X.CopyFromParent, X.InputOnly, X.CopyFromParent)
        window.convert_selection(clipboard, targets, prop, X.CurrentTime)
        connection.flush()
        deadline = time.monotonic() + .35
        while time.monotonic() < deadline:
            if not connection.pending_events():
                limit = max(0, deadline - time.monotonic())
                if not select.select([connection.fileno()], [], [], limit)[0]:
                    return False
                continue
            event = connection.next_event()
            if event.type != X.SelectionNotify:
                continue
            if (event.requestor != window or event.selection != clipboard
                    or event.target != targets or event.property != prop):
                return False
            value = window.get_property(prop, Xatom.ATOM, 0, 128, delete=True)
            if (not value or value.property_type != Xatom.ATOM or value.format != 32
                    or value.bytes_after or not 0 < len(value.value) <= 128):
                return False
            names = []
            for atom in value.value:
                name = connection.get_atom_name(atom)
                if not name or len(name) > 256 or time.monotonic() >= deadline:
                    return False
                names.append(name)
            return (connection.get_selection_owner(clipboard) == owner
                    and matches_raw_targets(names, target))
    except Exception:
        # Missing transport, owner gone or malformed reply. Do not log names.
        return False
    finally:
        if connection:
            try:
                connection.close()  # also destroys the private requestor window
            except Exception:
                pass
    return False


def _read(clipboard, target, cancel, done):
    """异步读取一个明确的 MIME；最多读上限加一字节，超长时丢弃整条。"""
    data = bytearray()
    limit = byte_limit(target)

    def chunk(stream, result):
        try:
            block = stream.read_bytes_finish(result).get_data()
            if not cancel.is_cancelled() and block:
                data.extend(block)
                if len(data) <= limit:
                    stream.read_bytes_async(min(65536, limit + 1 - len(data)), GLib.PRIORITY_DEFAULT,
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
                stream.read_bytes_async(min(65536, limit + 1), GLib.PRIORITY_DEFAULT, cancel, chunk)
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
        self.expiry = None
        self.search = self.rows = None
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
        self.hotkey = text("Super + V", "muted")
        header.append(self.hotkey)
        self.back = button(Gtk.Image.new_from_icon_name("window-close-symbolic"),
                           "收起　Esc", self.close)
        self.back.set_size_request(34, 34)
        header.append(self.back)
        self.panel.append(header)
        self.body = column(10)
        self.scroll = Gtk.ScrolledWindow(propagate_natural_height=True)
        self.scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.scroll.set_child(self.body)
        self.panel.append(self.scroll)

    def _unlocked(self, key, callback):
        # 已有会话轮询有时间间隔。显示历史、开启和每次新复制都额外核对锁屏，
        # 只允许一个在途探测，不阻塞 GTK，也不为快速连续复制堆积线程。
        self.pending[key] = callback
        if self.checking:
            return
        self.checking = True
        requested = self.pending.get("read")

        def probe():
            try:
                ok = self.status.collector.session.probe().get("reachable") is True
            except Exception:
                ok = False
            verified = bool(ok and requested and _raw_targets_safe(requested[1]))
            GLib.idle_add(self._checked, ok, requested, verified)

        threading.Thread(target=probe, daemon=True).start()

    def _checked(self, ok, requested=None, verified=False):
        self.checking = False
        pending, self.pending = self.pending, {}
        if self.status.stopped:
            self.history.disable()
            return False
        if self.status.owner.application.shell_state.locked or not ok:
            if "enable" in pending and self.window.get_visible():
                self.error.set_visible(True)
            else:
                self.reset()
        else:
            reading = pending.pop("read", None)
            for callback in pending.values():
                callback()
            if reading and self.history.enabled and reading[0] == self.history.generation:
                if reading != requested:
                    # A new owner arrived during a probe. Its formats must be
                    # checked independently, without spawning parallel reads.
                    self._unlocked("read", reading)
                elif verified:
                    self._start(*reading)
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
        width, height = owner.monitor[2:4]
        self.hotkey.set_visible(width >= 540)
        self.scroll.set_max_content_height(max(120, height - 190))
        self.panel.set_size_request(min(450, width - 106), -1)
        (self.window.add_css_class if width < 540 else self.window.remove_css_class)("compact")
        self._render()
        present_overlay(self.window)
        (self.search or self.back).grab_focus()

    def _empty_body(self):
        self.search = self.rows = self.notice = self.media = None
        while self.body.get_first_child():
            self.body.remove(self.body.get_first_child())

    def _render(self):
        self._empty_body()
        if not self.history.enabled:
            self.body.append(text("只在本次登录中开启", "section", xalign=0))
            self._hint(f"最多 {LIMIT} 条，合计 4 MiB。默认仅收新复制的短文本，15 分钟过期。"
                       "锁屏或停用即清空，不存盘、不上传。")
            self._hint("会跳过标为敏感的内容，但无法识别所有密码和验证码。复制隐私内容前，请先停用。")
            self.error = text("无法确认会话已解锁，请稍后重试。", "muted", visible=False)
            self.body.append(self.error)
            self.enable = self._action("开启历史", lambda: self._unlocked("enable", self._enable))
            self.enable.add_css_class("on")
            self.body.append(self.enable)
            return
        if not self.expiry:
            self.expiry = GLib.timeout_add_seconds(15, self._expire_items)
        self.search = Gtk.Entry(placeholder_text="搜索文本或文件名", max_length=120,
                                input_hints=Gtk.InputHints.PRIVATE | Gtk.InputHints.NO_SPELLCHECK)
        self.search.set_icon_from_icon_name(Gtk.EntryIconPosition.PRIMARY, "system-search-symbolic")
        self.search.connect("changed", lambda *_: self._refresh_rows())
        self.search.connect("activate", self._choose_first)
        self.body.append(self.search)
        self._hint("选择后回到原应用，按 Ctrl + V 粘贴。固定项保留 1 小时。清空历史不影响当前剪贴板。")
        self.rows = column(4)
        scroll = Gtk.ScrolledWindow(propagate_natural_height=True)
        scroll.set_max_content_height(min(286, max(96, self.status.owner.monitor[3] - 435)))
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_child(self.rows)
        self.body.append(scroll)
        self.notice = text("", "muted", xalign=0, wrap=True, visible=False)
        self.body.append(self.notice)
        self.media = Gtk.CheckButton(active=self.history.media)
        self.media.set_child(text("也保留 PNG 图片和本地文件引用", wrap=True, xalign=0))
        self.media.connect("toggled", self._media)
        self.body.append(self.media)
        self._hint("图片限 1 MiB，每次最多 16 个文件。无法识别图片中的隐私，取消勾选会移除这两类记录。")
        actions = Gtk.Box(spacing=10, homogeneous=True)
        self.clear = self._action("清空历史", self._clear)
        actions.append(self.clear)
        self.disable = self._action("停用并清空", self._disable)
        actions.append(self.disable)
        self.body.append(actions)
        self._refresh_rows()

    def _media(self, widget):
        self._cancel()
        self.history.set_media(widget.get_active())
        self._refresh_rows()

    def _expire_items(self):
        if self.history.expire() and self.rows:
            self._refresh_rows()
        return self.history.enabled

    def _message(self, message):
        if self.notice:
            self.notice.set_label(message)
            self.notice.set_visible(bool(message))

    def _refresh_rows(self):
        if not self.rows:
            return
        self._message("")
        self.history.expire()
        while self.rows.get_first_child():
            self.rows.remove(self.rows.get_first_child())
        found = self.history.matching(self.search.get_text())
        if not found:
            label = "没有匹配的记录" if self.history.items else "暂无记录，试试复制一段文本"
            self.rows.append(text(label, "muted", height_request=50, wrap=True))
        for value in found:
            row = Gtk.Box(spacing=6)
            content = Gtk.Box(spacing=8, margin_start=8, margin_end=8)
            kind = value.mime if isinstance(value, Attachment) else "text"
            glyph = {PNG: "image-x-generic", URI: "folder", "text": "text-x-generic"}[kind]
            content.append(Gtk.Image.new_from_icon_name(glyph + "-symbolic"))
            label = text(preview(value), xalign=0, hexpand=True, ellipsize=3)
            label.set_max_width_chars(26)
            content.append(label)
            choose = button(content, "复制并返回原应用", lambda item=value: self._choose(item))
            choose.set_hexpand(True)
            choose.set_size_request(-1, 40)
            row.append(choose)
            pinned = value in self.history.pins
            pin = button(Gtk.Image.new_from_icon_name("starred-symbolic" if pinned else "non-starred-symbolic"),
                         "取消固定" if pinned else "固定 1 小时", lambda item=value: self._pin(item))
            if pinned:
                pin.add_css_class("on")
            remove = button(Gtk.Image.new_from_icon_name("edit-delete-symbolic"),
                            "移除这一条", lambda item=value: self._remove(item))
            for control in (pin, remove):
                control.set_size_request(38, 38)
                row.append(control)
            self.rows.append(row)
        self.clear.set_sensitive(bool(self.history.items or self.cancel or "read" in self.pending))

    def _pin(self, value):
        ok = self.history.pin(value)
        self._refresh_rows()
        if not ok:
            self._message(f"记录已过期或已固定 {MAX_PINNED} 条。")

    def _remove(self, value):
        self._cancel()
        self.history.changed()
        self.history.remove(value)
        self._refresh_rows()

    def _choose_first(self, entry):
        found = self.history.matching(entry.get_text())
        if found:
            self._choose(found[0])

    def _hint(self, value):
        hint = text(value, "power-hint", xalign=0, wrap=True, wrap_mode=2)
        hint.set_max_width_chars(30)
        self.body.append(hint)

    @staticmethod
    def _action(label, callback):
        widget = Gtk.Button(label=label)
        widget.add_css_class("tile")
        widget.set_size_request(-1, 40)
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
        target = choose_target(clipboard.get_formats().get_mime_types(), self.history.media)
        if target:
            self._unlocked("read", (generation, target))

    def _start(self, generation, target):
        if generation != self.history.generation or not self.history.enabled:
            return
        if choose_target(self.clipboard.get_formats().get_mime_types(), self.history.media) != target:
            return
        self.cancel = Gio.Cancellable()
        self.timeout = GLib.timeout_add(2500, self._expired)
        _read(self.clipboard, target, self.cancel, lambda data: self._received(generation, data, target))

    def _received(self, generation, data, target="text/plain"):
        if generation == self.history.generation and self.cancel:
            self._cancel()
            if self.status.owner.application.shell_state.locked:
                self.reset()
                return
            if choose_target(self.clipboard.get_formats().get_mime_types(), self.history.media) != target:
                return
            if self.history.accept(generation, data, target) and self.window.get_visible():
                self._refresh_rows()

    def _expired(self):
        self.timeout = None
        self._cancel()
        self._message("读取已超时，本次内容未保留。")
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
        if self.history.enabled and 0 <= index < len(self.history.items):
            self._choose(self.history.items[index])

    def _choose(self, item):
        self._unlocked("copy", lambda: self._restore(item))

    def _restore(self, item):
        self.history.expire()
        if not self.window.get_visible() or not self.history.enabled or item not in self.history.when:
            self._refresh_rows()
            return
        # No injected keys. The user chooses the destination and paste command.
        if isinstance(item, Attachment):
            provider = Gdk.ContentProvider.new_for_bytes(item.mime, GLib.Bytes.new(item.data))
            if not self.clipboard.set_content(provider):
                self._message("复制失败，请在原应用中重新复制。")
                return
        else:
            self.clipboard.set(item)
        if self.clipboard.is_local():
            self.close()
        else:
            self._message("剪贴板已更改，请重新选择。")

    def _clear(self):
        self._cancel()
        self.pending.pop("copy", None)
        self.history.clear()
        self.search.set_text("")
        self._refresh_rows()

    def _disable(self):
        self.pending.clear()
        self._cancel()
        self.history.disable()
        if getattr(self, "expiry", None):
            GLib.source_remove(self.expiry)
            self.expiry = None
        if self.listener:
            self.clipboard.disconnect(self.listener)
            self.listener = self.clipboard = None
        if self.window.get_visible():
            self._render()

    def close(self):
        self.pending.pop("copy", None)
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
