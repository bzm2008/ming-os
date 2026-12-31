"""GTK4 settings rows for the same controls used by the shell and media keys."""
from pathlib import Path
import sys
import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk, Pango

for _base in (Path(__file__).resolve().parents[1] / "desktop" / "shell",
              Path("/usr/lib/ming-os"), Path("/usr/local/lib/ming-os")):
    if (_base / "ming_shell" / "levels27.py").is_file():
        sys.path.insert(0, str(_base))
        break

from ming_shell import levels27, sounds27


def _async(task, deliver):
    def worker():
        try:
            result = task()
        except Exception:
            result = None
        GLib.idle_add(deliver, result)

    threading.Thread(target=worker, daemon=True).start()


def _button(label, activate):
    widget = Gtk.Button(label=label, valign=Gtk.Align.CENTER)
    widget.connect("clicked", lambda _button: activate())
    return widget


def _device_text(result):
    """Show an actionable reason or a short label. Keep hardware identifiers out of the row."""
    if not result:
        return "设备暂时不可用。", None
    reason = result.get("reason")
    if reason:
        return reason, None
    if not result.get("available") or result.get("ok") is False:
        return "设备暂时不可用。", None
    label = result.get("label") or "当前设备"
    description = result.get("description")
    tooltip = description.strip() if isinstance(description, str) else ""
    return label, tooltip if tooltip and tooltip != label else None


class LevelRow:
    """Only one outstanding operation. A drag keeps its original target."""

    def __init__(self, group, name, title, port=None):
        self.name = name
        self.port = port
        self.pending = self.timer = self.target = None
        self.busy = self.closed = False
        self.row = Adw.PreferencesRow(title=title, activatable=False, use_markup=False)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4,
                      margin_top=12, margin_bottom=12, margin_start=16, margin_end=16)
        self.row.set_child(box)
        header = Gtk.Box(spacing=8)
        caption = Gtk.Label(label=title, hexpand=True, xalign=0, wrap=True,
                            wrap_mode=Pango.WrapMode.WORD_CHAR)
        caption.add_css_class("ming-level-title")
        header.append(caption)
        self.value = Gtk.Label(label="—")
        self.value.add_css_class("ming-level-value")
        header.append(self.value)
        self.action = None
        if name == "volume":
            self.action = _button("静音", lambda: self.queue(None, toggle=True))
        if name == "software":
            self.action = _button("恢复原亮度", lambda: self.queue(100))
        if self.action:
            self.action.set_sensitive(False)
            header.append(self.action)
        box.append(header)
        self.scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
        self.scale.add_css_class("ming-level-scale")
        self.scale.set_hexpand(True)
        self.scale.set_draw_value(False)
        self.scale.set_sensitive(False)
        self.scale.update_property([Gtk.AccessibleProperty.LABEL], [title])
        self.handler = self.scale.connect(
            "value-changed", lambda slider: self.queue(round(slider.get_value())))
        release = Gtk.GestureClick()
        release.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        release.connect("released", lambda *_: self.flush())
        self.scale.add_controller(release)
        box.append(self.scale)
        self.note = Gtk.Label(label="正在读取…", xalign=0, wrap=True, hexpand=True, use_markup=False)
        self.note.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.note.set_max_width_chars(50)
        self.note.add_css_class("ming-level-note")
        box.append(self.note)
        group.add(self.row)
        self.refresh()

    def close(self):
        self.closed = True
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = None

    def refresh(self):
        if not self.closed and not self.busy and not self.pending:
            self._operate()

    def queue(self, value, toggle=False):
        if not self.target or self.closed:
            return
        if value is not None:
            self.value.set_text("%d%%" % value)
        self.pending = (value, toggle, self.target)
        if self.timer:
            GLib.source_remove(self.timer)
        self.timer = GLib.timeout_add(1 if toggle else 150, self.flush)

    def flush(self):
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = None
        if self.pending and not self.busy and not self.closed:
            request, self.pending = self.pending, None
            self._operate(*request)
        return False

    def _operate(self, value=None, toggle=False, target=None):
        self.busy = True
        if self.action and target:
            self.action.set_sensitive(False)

        def task():
            if self.port:
                fn = levels27.ddc if self.name == "ddc" else levels27.software
                return fn(self.port, value)
            if target:
                return levels27.write_control(self.name, value, expected=target, toggle=toggle)
            return levels27.read_control(self.name)

        _async(task, lambda result: self._show(result, bool(target)))

    def _show(self, result, user_write=False):
        self.busy = False
        if self.closed:
            return False
        if self.pending and result and self.pending[2] == result["target"]:
            if not self.timer:
                self.flush()
            return False
        self.pending = None
        if user_write:
            if self.name == "volume" and sounds27.cue_for_volume(result):
                sounds27.play_async("volume")
            elif not result or not result.get("ok"):
                sounds27.play_async("warning")
        ready = bool(result and result["available"])
        self.target = result["target"] if ready else None
        self.scale.set_sensitive(ready)
        if self.action:
            self.action.set_sensitive(ready)
        note, description = _device_text(result)
        self.note.set_text(note)
        # Plain text only. Clear the previous device's tooltip on loss, error or replacement.
        self.note.set_tooltip_text(description)
        warning = not ready or bool(result.get("reason")) or result.get("ok") is False
        (self.note.add_css_class if warning else self.note.remove_css_class)("ming-level-reason")
        (self.value.remove_css_class if ready else self.value.add_css_class)("ming-level-offline")
        if not ready:
            self.value.set_text("不可用")
            return False
        if self.name == "volume":
            self.action.set_label("取消静音" if result["muted"] else "静音")
        self.scale.handler_block(self.handler)
        try:
            self.scale.set_range(min(99, result["minimum"]), 100)
            self.scale.set_value(result["level"])
        finally:
            self.scale.handler_unblock(self.handler)
        self.value.set_text("已静音" if result["muted"] else "%d%%" % result["level"])
        return False


class LevelControls:
    def __init__(self, box):
        self.group = Adw.PreferencesGroup(title="当前设备")
        self.group.set_header_suffix(_button("刷新设备", self.refresh))
        box.append(self.group)
        self.controls = [LevelRow(self.group, "volume", "输出音量"),
                         LevelRow(self.group, "brightness", "内屏亮度")]
        self.external = Adw.PreferencesGroup(
            title="外接显示器", description="按接口选择显示器。软件调暗仅改变画面，恢复至 100% 即可撤销。")
        box.append(self.external)
        self.ports = None
        self.devices = []
        self.rows = []
        self.timer = None
        self.group.connect("map", self._mapped)
        self.group.connect("unmap", self._unmapped)
        self.refresh_ports()

    def _mapped(self, *_):
        if not self.timer:
            self.timer = GLib.timeout_add_seconds(3, self._tick)

    def _unmapped(self, *_):
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = None

    def _tick(self):
        self.refresh()
        return True

    def refresh(self):
        for control in self.controls:
            control.refresh()
        self.refresh_ports()

    def refresh_ports(self):
        ports = levels27.external_ports()
        if self.ports == ports:
            return
        self.ports = ports
        for control in self.devices:
            control.close()
        for row in self.rows:
            self.external.remove(row)
        self.devices.clear()
        self.rows.clear()
        self.external.set_visible(bool(ports))
        for port in ports:
            row = Adw.ActionRow(title=port["label"], use_markup=False)
            for name, label in (("ddc", "检测 DDC/CI"), ("software", "软件调暗")):
                row.add_suffix(_button(label, lambda n=name, p=port: self.choose(n, p)))
            self.external.add(row)
            self.rows.append(row)

    def choose(self, name, port):
        if port not in self.ports:
            return
        for control in self.devices:
            if control.name == name and control.port == port:
                control.refresh()
                return
        title = ("硬件亮度" if name == "ddc" else "软件调暗") + " · " + port["label"]
        control = LevelRow(self.external, name, title, port)
        self.devices.append(control)
        self.rows.append(control.row)


def add_level_controls(box):
    return LevelControls(box)
