#!/usr/bin/python3 -I
"""Ming storage inventory / policy UI. Runs in the desktop user's session."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import threading

LIB = Path("/usr/local/lib/ming-os")
sys.path.insert(0, str(LIB if Path(__file__).parent == Path("/usr/local/bin") else Path(__file__).parent))
import ming_storage_disks as disks


def window(focus):
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, GLib, Gtk

    class Manager(Adw.ApplicationWindow):
        def __init__(self, app):
            super().__init__(application=app, title="磁盘与保存位置", default_width=680, default_height=580)
            layout = Adw.ToolbarView()
            bar = Adw.HeaderBar()
            self.refresh = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="重新检测")
            self.refresh.connect("clicked", self.reload)
            bar.pack_end(self.refresh)
            layout.add_top_bar(bar)
            self.toast = Adw.ToastOverlay()
            self.toast.set_child(layout)
            self.set_content(self.toast)
            self.scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
            layout.set_content(self.scroll)
            self.reload()

        def task(self, fn, callback):
            self.refresh.set_sensitive(False)
            self.scroll.set_sensitive(False)

            def finish(value, error):
                self.refresh.set_sensitive(True)
                self.scroll.set_sensitive(True)
                if error:
                    self.toast.add_toast(Adw.Toast.new(error))
                else:
                    callback(value)
                return GLib.SOURCE_REMOVE

            def work():
                try:
                    value = fn()
                except Exception as exc:
                    error = str(exc) if isinstance(exc, ValueError) else "操作未完成，请检查磁盘和权限后刷新。"
                    GLib.idle_add(finish, None, error)
                else:
                    GLib.idle_add(finish, value, None)
            threading.Thread(target=work, daemon=True).start()

        def reload(self, *_):
            self.task(disks.snapshot, self.render)

        def action(self, row, text, fn):
            button = Gtk.Button(label=text, valign=Gtk.Align.CENTER)
            button.connect("clicked", lambda *_: fn())
            row.add_suffix(button)
            row.set_activatable_widget(button)

        def browse(self, volume):
            if volume["mountpoint"]:
                def current():
                    disks.verify(self.before, volume, disks.snapshot())
                    return volume["mountpoint"]
                self.task(current, self.open)
                return
            dialog = Adw.MessageDialog(transient_for=self, heading="只读打开此分区？",
                                       body=volume["path"] + " · " + volume["reason"] +
                                       "\n不修复、不解锁、不加入自动保存。")
            dialog.add_response("cancel", "取消")
            dialog.add_response("open", "只读打开")
            dialog.set_close_response("cancel")
            dialog.connect("response", lambda _, key: self.task(
                lambda: disks.read_only_mount(self.before, volume), self.open) if key == "open" else None)
            dialog.present()

        def open(self, point):
            subprocess.Popen(["/usr/local/bin/ming-files", Path(point).as_uri()])
            self.reload()

        def render(self, before):
            self.before = before
            page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20, margin_start=18,
                           margin_end=18, margin_top=12, margin_bottom=18)
            self.scroll.set_child(page)
            info = Gtk.Label(label="只检测，不自动挂载或修复。已挂载的卷保留原权限。"
                                   "系统启动、更新和回滚空间不参与分配。", xalign=0, wrap=True)
            page.append(info)
            if not before.disks:
                page.append(Adw.StatusPage(title="未发现可识别的磁盘", icon_name="drive-harddisk-symbolic"))
            for disk in before.disks:
                group = Adw.PreferencesGroup(title=disk["path"], description="  ·  ".join((
                    GLib.format_size(disk["size"]), disk["transport"].upper(),
                    disk["partition_table"].upper(), "可移动或热插拔" if disk["removable"] else "固定设备")))
                page.append(group)
                for item in before.volumes:
                    if item["disk"] != disk["path"]:
                        continue
                    title = "  ·  ".join((item["path"], item["filesystem"].upper() or "未知",
                                         GLib.format_size(item["size"])))
                    row = Adw.ActionRow(title=title, subtitle=item["reason"] + (
                        "\n" + item["mountpoint"] if item["mountpoint"] else ""), use_markup=False)
                    group.add(row)
                    if item["path"] == focus:
                        row.add_css_class("accent")
                    if item["can_mount"] or item["mountpoint"]:
                        self.action(row, "只读打开" if item["can_mount"] else "打开",
                                    lambda volume=item: self.browse(volume))

    app = Adw.Application(application_id="os.ming.StoragePlan")
    app.connect("activate", lambda app: (app.get_active_window() or Manager(app)).present())
    return app.run([sys.argv[0]])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["inventory", "show"], nargs="?", default="show")
    parser.add_argument("--focus")
    args = parser.parse_args()
    if args.action == "inventory":
        try:
            print(json.dumps(disks.snapshot().public(), ensure_ascii=False))
            return 0
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
            print('{"schema":1,"disks":[],"volumes":[],"error":"无法确认磁盘状态"}')
            return 2
    if os.getuid() == 0:
        return 1
    return window(args.focus)


if __name__ == "__main__":
    sys.exit(main())
