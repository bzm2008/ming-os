#!/usr/bin/python3
"""GTK 3 frontend for Ming 文件校验."""
import os
from pathlib import Path
import sys
import threading
import time

import gi
from gi.repository import GLib

# On X11 GDK derives WM_CLASS during initialization.
if __name__ == "__main__":
    GLib.set_prgname("ming-checksum")

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gio, Gtk
from core import Cancelled, VerificationError, expected_from_file, expected_from_text, verify

APP_ID = "cn.scahub.MingChecksum"


class Window(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="铭 · 文件校验")
        self.set_default_size(620, 470)
        self.set_icon_name("ming-checksum")
        self.target_path = self.manifest_path = None
        self.pending = None
        self.closed = False
        self.actual_value = ""
        self.connect("destroy", self.on_close)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin=22)
        self.add(body)
        title = Gtk.Label(label="文件校验", xalign=0)
        title.set_markup('<span size="xx-large" weight="bold">文件校验</span>')
        body.pack_start(title, False, False, 0)
        body.pack_start(self.label("核对 ISO、安装包或其他本地文件的 SHA-256。"), False, False, 0)

        self.target, self.target_button = self.file_row(body, "1. 待校验文件（可拖入）", "target")
        self.manifest, self.manifest_button = self.file_row(body, "2. SHA-256 清单（可拖入）", "manifest")
        paste_label = self.label("或直接粘贴来源提供的 SHA-256 值")
        self.entry = Gtk.Entry(placeholder_text="64 位十六进制字符", max_length=256)
        self.entry.set_input_purpose(Gtk.InputPurpose.FREE_FORM)
        paste_label.set_mnemonic_widget(self.entry)
        self.entry.connect("changed", self.on_edit)
        self.entry.connect("activate", lambda *_: self.start())
        body.pack_start(paste_label, False, False, 0)
        body.pack_start(self.entry, False, False, 0)

        actions = Gtk.Box(spacing=8)
        self.run_button = Gtk.Button.new_with_label("开始校验")
        self.run_button.get_style_context().add_class("suggested-action")
        self.run_button.connect("clicked", lambda *_: self.start())
        self.cancel_button = Gtk.Button.new_with_label("取消")
        self.cancel_button.connect("clicked", lambda *_: self.cancel())
        self.copy_button = Gtk.Button.new_with_label("复制实际值")
        self.copy_button.connect("clicked", self.copy_actual)
        for button in (self.run_button, self.cancel_button, self.copy_button):
            actions.pack_start(button, False, False, 0)
        body.pack_start(actions, False, False, 0)

        self.progress = Gtk.ProgressBar(show_text=True)
        self.status = self.label("就绪。请选择文件和校验值。")
        body.pack_start(self.progress, False, False, 0)
        body.pack_start(self.status, False, False, 0)
        digest_row = self.label("实际 SHA-256：")
        body.pack_start(digest_row, False, False, 0)
        self.actual = Gtk.Entry(editable=False, placeholder_text="校验后显示")
        digest_row.set_mnemonic_widget(self.actual)
        body.pack_start(self.actual, False, False, 0)
        body.pack_end(self.label("文件不会上传。哈希一致不等于来源可信，请使用可信渠道发布的校验值。"), False, False, 0)
        self.sync()

    @staticmethod
    def label(text):
        l = Gtk.Label(label=text, xalign=0)
        l.set_line_wrap(True)
        return l

    def file_row(self, body, title, kind):
        row = Gtk.Box(spacing=8)
        area = Gtk.EventBox()
        label = Gtk.Entry(editable=False, placeholder_text=title, hexpand=True)
        label.get_accessible().set_name(title)
        area.add(label)
        for widget in (area, label):
            widget.drag_dest_set(Gtk.DestDefaults.ALL, [Gtk.TargetEntry.new("text/uri-list", 0, 0)], Gdk.DragAction.COPY)
            widget.connect("drag-data-received", self.receive_drop, kind)
        button = Gtk.Button.new_with_label("选择文件…" if kind == "target" else "选择清单…")
        button.connect("clicked", lambda *_: self.choose(kind))
        row.pack_start(area, True, True, 0)
        row.pack_start(button, False, False, 0)
        body.pack_start(row, False, False, 0)
        return label, button

    def receive_drop(self, widget, context, x, y, selection, info, stamp, kind):
        paths = selection.get_uris() or []
        path = Gio.File.new_for_uri(paths[0]).get_path() if len(paths) == 1 else None
        ok = bool(path and not self.pending)
        if ok:
            self.set_path(kind, path)
        elif not self.pending:
            self.status.set_text("一次拖入一个本地文件。")
        Gtk.drag_finish(context, ok, False, stamp)

    def choose(self, kind):
        d = Gtk.FileChooserNative.new("选择待校验文件" if kind == "target" else "选择 SHA-256 清单",
                                      self, Gtk.FileChooserAction.OPEN, "选择", "取消")
        try:
            if d.run() == Gtk.ResponseType.ACCEPT:
                path = d.get_filename()
                if path:
                    self.set_path(kind, path)
        finally:
            d.destroy()

    def set_path(self, kind, path):
        if self.pending:
            return
        if kind == "target":
            self.target_path = path
            self.target.set_text(Path(path).name)
            self.target.set_tooltip_text(path)
        else:
            self.manifest_path = path
            self.manifest.set_text(Path(path).name)
            self.manifest.set_tooltip_text(path)
            self.entry.set_text("")
        self.reset_result()

    def on_edit(self, *_):
        if self.entry.get_text().strip():
            self.manifest_path = None
            self.manifest.set_text("")
            self.manifest.set_tooltip_text(None)
        self.reset_result()

    def reset_result(self):
        self.actual_value = ""
        self.actual.set_text("")
        self.progress.set_fraction(0)
        self.progress.set_text("0%")
        self.status.set_text("就绪。请选择文件和校验值。")
        self.sync()

    def sync(self):
        busy = self.pending is not None
        for control in (self.target_button, self.manifest_button, self.entry, self.target, self.manifest):
            control.set_sensitive(not busy)
        self.run_button.set_sensitive(not busy and bool(self.target_path and (self.manifest_path or self.entry.get_text().strip())))
        self.cancel_button.set_sensitive(busy and not self.pending.is_set())
        self.copy_button.set_sensitive(not busy and bool(self.actual_value))

    def start(self):
        if not self.run_button.get_sensitive():
            return
        self.reset_result()
        token = self.pending = threading.Event()
        target, manifest, text = self.target_path, self.manifest_path, self.entry.get_text()
        self.status.set_text("正在读取并校验…")
        self.sync()

        def work():
            last = 0.0

            def progress(done, total):
                nonlocal last
                now = time.monotonic()
                if now - last >= 0.10 or done == total:
                    last = now
                    GLib.idle_add(self.show_progress, token, done, total)

            try:
                expected = expected_from_file(manifest, Path(target).name) if manifest else expected_from_text(text, Path(target).name)
                result = verify(target, expected, progress, token.is_set)
                GLib.idle_add(self.finish, token, result, "")
            except Cancelled:
                GLib.idle_add(self.finish, token, None, "校验已取消。")
            except (OSError, VerificationError) as error:
                GLib.idle_add(self.finish, token, None, f"无法完成校验：{error}")

        threading.Thread(target=work, daemon=True, name="ming-sha256").start()

    def show_progress(self, token, done, total):
        if not self.closed and self.pending is token and not token.is_set():
            fraction = min(1.0, done / total) if total else 0
            self.progress.set_fraction(fraction)
            self.progress.set_text(f"{fraction:.0%}")
        return GLib.SOURCE_REMOVE

    def finish(self, token, result, message):
        if self.closed or self.pending is not token:
            return GLib.SOURCE_REMOVE
        self.pending = None
        if token.is_set():
            result, message = None, "校验已取消。"
        if result:
            self.actual_value = result.actual
            self.actual.set_text(result.actual)
            self.progress.set_fraction(1)
            self.progress.set_text("100%")
            self.status.set_text("✓ 校验通过：SHA-256 一致。" if result.matches
                                 else "✕ 校验不通过：SHA-256 不一致。请不要使用此文件，建议从可信来源重新下载。")
        else:
            self.progress.set_fraction(0)
            self.progress.set_text("0%")
            self.status.set_text(message)
        self.sync()
        return GLib.SOURCE_REMOVE

    def cancel(self):
        if self.pending:
            self.pending.set()
            self.status.set_text("正在取消…")
            self.sync()

    def copy_actual(self, *_):
        if self.actual_value:
            Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text(self.actual_value, -1)

    def on_close(self, *_):
        self.closed = True
        if self.pending:
            self.pending.set()


class Application(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_OPEN)

    def do_activate(self):
        window = self.get_active_window() or Window(self)
        window.show_all()
        window.present()

    def do_open(self, files, _n_files, _hint):
        self.activate()
        window = self.get_active_window()
        if len(files) == 1 and files[0].get_path():
            window.set_path("target", files[0].get_path())


if __name__ == "__main__":
    sys.exit(Application().run(sys.argv))
