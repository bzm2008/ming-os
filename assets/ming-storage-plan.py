#!/usr/bin/python3 -I
"""Ming storage inventory / policy UI. Runs in the desktop user's session."""
import importlib.util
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
import ming_storage_routes as routes

HOME = Path.home()


def state():
    data = routes.policy(HOME)
    choices = routes.targets(HOME)
    return data, choices


def planned_paths(data, choices):
    paths = {}
    for purpose, name in routes.FOLDERS.items():
        target = routes.choose(data, choices, purpose)
        paths[purpose] = str(target.root.path / name) if target else None
    return paths


def report():
    data, choices = state()
    paths = planned_paths(data, choices)
    return {"schema": 1, "enabled": data["enabled"], "pinned": bool(data["preferred"]),
            "offline": len(set(data["approved"]) - {t.uuid for t in choices
                            if routes.authorized(data, t)}),
            "paths": paths, "pending": bool((data["transfer"] or {}).get("pending"))}


def window(focus):
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gio, GLib, Gtk

    class Manager(Adw.ApplicationWindow):
        def __init__(self, app):
            super().__init__(application=app, title="磁盘与保存位置", default_width=680, default_height=580)
            layout = Adw.ToolbarView()
            bar = Adw.HeaderBar()
            try:
                spec = importlib.util.spec_from_file_location(
                    "ming_window_controls", "/usr/local/lib/ming-os/ming-cursors27/window_controls.py")
                csd = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(csd)
                csd.attach(self, bar)
            except (ImportError, OSError, AttributeError, TypeError):
                pass
            self.refresh = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="重新检测")
            self.refresh.connect("clicked", self.reload)
            bar.pack_end(self.refresh)
            layout.add_top_bar(bar)
            self.toast = Adw.ToastOverlay()
            self.toast.set_child(layout)
            self.set_content(self.toast)
            self.scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
            layout.set_content(self.scroll)
            self.focus_mount = focus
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
            def inspect():
                before = disks.snapshot()
                try:
                    policy, choices = state()
                    paths = planned_paths(policy, choices)
                except (OSError, ValueError, RuntimeError):
                    policy, choices, paths = None, [], {}
                return before, policy, choices, paths
            self.task(inspect, self.render)

        def action(self, row, text, fn):
            button = Gtk.Button(label=text, valign=Gtk.Align.CENTER)
            button.connect("clicked", lambda *_: fn())
            row.add_suffix(button)
            row.set_activatable_widget(button)

        def preview(self, volume, parts=(), offset=0):
            def display(result):
                rows, more = result
                page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_start=16,
                               margin_end=16, margin_top=12, margin_bottom=16)
                back = Gtk.Button(label="返回上级" if parts else "返回磁盘列表", halign=Gtk.Align.START)
                back.connect("clicked", lambda *_: self.preview(volume, parts[:-1]) if parts else self.reload())
                page.append(back)
                path = Path(volume["mountpoint"]).joinpath(*parts)
                group = Adw.PreferencesGroup(title="只读目录预览", description=(
                    "只查看名称和大小，不打开文件、不跟随链接。原有可写挂载未改变。"
                    "如需复制，请先在磁盘工具中安全卸载，再从此处只读打开。"))
                page.append(Gtk.Label(label=str(path), xalign=0, wrap=True, wrap_mode=2, selectable=True))
                page.append(group)
                for name, kind, size in rows:
                    visible = name.encode("utf-8", "replace").decode()
                    safe = name.isprintable() and name == visible
                    if not safe:
                        visible = ascii(visible)
                    folder = kind == "directory" and safe
                    detail = ("文件夹" if folder else
                              GLib.format_size(size) if kind == "file" else "特殊项目，仅显示名称")
                    row = Adw.ActionRow(title=visible, subtitle=detail, use_markup=False)
                    row.add_prefix(Gtk.Image.new_from_icon_name("folder-symbolic" if folder
                                                                else "text-x-generic-symbolic"))
                    group.add(row)
                    if folder:
                        self.action(row, "查看", lambda child=name: self.preview(volume, (*parts, child)))
                if not rows:
                    page.append(Gtk.Label(label="此文件夹为空。"))
                pager = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER)
                for label, next_page in (("上一页", offset-80), ("下一页", offset+80)):
                    if next_page < 0 or next_page > 100000 or next_page > offset and not more:
                        continue
                    button = Gtk.Button(label=label)
                    button.connect("clicked", lambda _, n=next_page: self.preview(volume, parts, n))
                    pager.append(button)
                page.append(pager)
                self.scroll.set_child(page)
                self.scroll.get_vadjustment().set_value(0)
                back.grab_focus()

            def inspect():
                try:
                    return disks.list_preview(self.before, volume, parts, offset)
                except PermissionError:
                    raise ValueError("当前账户无法无写入地预览此目录。请在原系统核对权限。") from None
            self.task(inspect, display)

        def browse(self, volume):
            if disks.preview_only(volume):
                self.preview(volume)
                return
            before = self.before
            if volume["mountpoint"]:
                self.task(lambda: disks.open_location(before, volume)[0], self.open)
                return
            dialog = Adw.MessageDialog(transient_for=self, heading="只读打开此分区？",
                                       body=volume["path"] + " · " + volume["reason"] +
                                       "\n不修复、不解锁、不加入自动保存。")
            dialog.add_response("cancel", "取消")
            dialog.add_response("open", "只读打开")
            dialog.set_close_response("cancel")
            dialog.set_default_response("cancel")
            dialog.connect("response", lambda _, key: self.task(
                lambda: disks.open_location(before, volume, True)[0], self.open) if key == "open" else None)
            dialog.present()

        def open(self, point):
            subprocess.Popen(["/usr/local/bin/ming-files", Path(point).as_uri()])
            self.reload()

        def confirm(self, title, details, fn):
            dialog = Adw.MessageDialog(transient_for=self, heading=title, body=details)
            dialog.add_response("no", "取消")
            dialog.add_response("yes", "确认")
            dialog.set_close_response("no")
            dialog.connect("response", lambda _, key: fn() if key == "yes" else None)
            dialog.present()

        def change(self, action, target=None):
            self.task(lambda: routes.configure(HOME, action, target), lambda _: self.reload())

        def join(self):
            chooser = Gtk.FileChooserNative(title="选择已挂载内置盘根目录下的私有文件夹",
                transient_for=self, action=Gtk.FileChooserAction.SELECT_FOLDER, accept_label="选择")

            def selected(dialog, result):
                item = dialog.get_file() if result == Gtk.ResponseType.ACCEPT else None
                dialog.destroy()
                if item and item.get_path():
                    path = Path(item.get_path())
                    self.confirm("加入我的存储？", str(path) + "\n仅供浏览、搜索和手动复制，自动保存需要另行授权。",
                                 lambda: self.task(lambda: routes.storage.join_folder(HOME, path),
                                                   lambda _: self.reload()))
            chooser.connect("response", selected)
            chooser.show()

        def migrate(self):
            chooser = Gtk.FileDialog(title="选择要转存的个人文件")

            def selected(dialog, result):
                try:
                    path = dialog.open_finish(result).get_path()
                except GLib.Error:
                    return
                if not path:
                    return
                source = Path(path)
                kind = routes.storage.category(source)
                if kind not in routes.FOLDERS:
                    kind = "downloads"

                def preview():
                    target = routes.route(HOME, kind, source.lstat().st_size)
                    if not target:
                        raise ValueError("授权目录不可用或空间不足，请检查磁盘。")
                    return target

                def ready(target):
                    def begin():
                        self.progress.set_fraction(0)
                        self.progress.set_visible(True)
                        step = [0]

                        def update(done, total):
                            percent = done * 100 // max(total, 1)
                            if percent != step[0]:
                                step[0] = percent
                                GLib.idle_add(self.progress.set_fraction, percent / 100)

                        def copy():
                            try:
                                return routes.migrate(HOME, source, kind, target, update)
                            finally:
                                GLib.idle_add(self.progress.set_visible, False)
                        self.task(copy, lambda _: self.reload())

                    self.confirm("校验并转存此文件？", str(source) + "\n→ " +
                                 str(target.root.path / routes.FOLDERS[kind] / source.name) +
                                 "\n原件保留，不替换同名文件。副本仅本人可读写，不复制扩展属性或执行权限。", begin)
                self.task(preview, ready)
            chooser.open(self, None, selected)

        def controls(self, page, data, choices, paths):
            group = Adw.PreferencesGroup(title="自动保存", description=(
                "仅使用另行授权的内置 ext4 或 XFS 私有目录。每盘保留至少 10% 和 512 MiB。"
                "按用途和可用空间选择，授权盘不可用时，暂停自动保存。请手动选择位置或关闭策略。"))
            page.append(group)

            def add(title, subtitle, label=None, fn=None):
                row = Adw.ActionRow(title=title, subtitle=subtitle, use_markup=False)
                group.add(row)
                if label:
                    self.action(row, label, fn)
                return row

            if data is None:
                add("保存策略不可用", "请检查主目录权限和存储设置文件。未启用自动写入。")
                return
            add("已挂载的内置数据盘", "加入已有的个人私有文件夹。不会挂载为可写、格式化或修改分区。",
                "加入", self.join)
            approved = dict(data["approved"])
            if approved:
                active = data["enabled"]
                add("已启用" if active else "已关闭", "应用新建内容按需分配，旧文件留在原处。",
                    "关闭" if active else "开启", lambda: self.change("disable" if active else "enable"))
            for t in choices:
                path, root = str(t.root.path), t.root
                details = " · ".join(("固态" if root.fast else "机械", "可分配 " + GLib.format_size(t.budget),
                    "健康检查未报告故障" if t.healthy else "无健康读数"))
                if not routes.authorized(data, t):
                    def allow(target=t):
                        self.confirm("允许应用自动保存并开启分配？",
                                     str(target.root.path) + "\n若蘅下载、铭录、相册、互传和软件包缓存可以在此建立私有目录。AppImage 安装另行确认。"
                                     "会在所选目录创建私有标识 .ming-storage-id，以便重连时核对。"
                                     "不会移动系统组件、应用配置或已有个人文件。",
                                     lambda: self.change("approve", target))
                    add(path, details, "重新授权" if t.uuid in approved else "授权", allow)
                else:
                    del approved[t.uuid]
                    pinned = data["preferred"] == t.uuid
                    add(path, details, "取消首选" if pinned else "设为首选",
                        lambda target=t, off=pinned: self.change("unpin" if off else "prefer", target))
                    add("已授权 · " + root.path.name, "撤销后保留原文件。", "撤销",
                        lambda key=t.uuid: self.change("revoke", key))
            for key in approved:
                add(("首选盘" if key == data["preferred"] else "已授权目录") + "暂不可用",
                    "设备离线、健康告警、权限或身份变化。请按原样连接后刷新。标识尾号 " + key[-6:],
                    "撤销", lambda uid=key: self.change("revoke", uid))
            if data["preferred"] in approved:
                add("首选盘暂不可用", "不会自动换盘。可保留授权，改由系统在已授权的内盘之间选择。",
                    "取消首选", lambda: self.change("unpin"))
            if data["enabled"]:
                labels = {"applications": "受管 AppImage 程序文件", "cache": "软件包下载缓存",
                          "scratch": "铭录剪辑缓存", "browser": "若蘅下载"}
                for purpose, path in paths.items():
                    if path:
                        add(labels.get(purpose, routes.FOLDERS[purpose]), path)
                    elif purpose == "applications":
                        add("受管 AppImage 暂不可用", "需要连接有足够空间且允许执行的授权内盘。不会更改挂载选项。")
                    elif purpose == "browser":
                        add("若蘅下载暂不可用", "请另选位置。安全余量之外还需 128 MiB 可用空间。")
                add("应用安装位置", "受管 AppImage 的程序文件和下载缓存独立选择。系统 DEB 与 A/B 升级文件保留在系统盘。")
                add("若蘅下载设置", "重启若蘅后生效。下载前确认保存位置，已有手动设置优先。若授权盘离线，请另选目录。")
                add("转存已有文件", "回读校验成功后发布副本，保留原件。",
                    "选文件", self.migrate)
                self.progress = Gtk.ProgressBar(show_text=True, visible=False)
                page.append(self.progress)
            transfer = data["transfer"]
            if transfer:
                target = next((t for t in choices if t.uuid == transfer["uuid"] and routes.authorized(data, t)), None)
                destination = (str(target.root.path / routes.FOLDERS[transfer["purpose"]] / transfer["name"])
                               if target else "请重新连接原目标盘查看")
                add("上次转存可能中断，请核实" if transfer["pending"] else "已校验并保存",
                    transfer["source"] + "\n→ " + destination + "\n清除记录不删除文件。",
                    "清除记录", lambda: self.change("clear"))

        def render(self, result):
            before, data, choices, paths = result
            self.before = before
            matched = next((v for v in before.volumes if self.focus_mount and
                            v["mountpoint"] == self.focus_mount and disks.preview_only(v)), None)
            self.focus_mount = None
            page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20, margin_start=18,
                           margin_end=18, margin_top=12, margin_bottom=18)
            self.scroll.set_child(page)
            info = Gtk.Label(label="只检测，不自动挂载或修复。已挂载的卷保留原权限。"
                                   "系统启动、更新和回滚空间不参与分配。", xalign=0, wrap=True)
            page.append(info)
            if not before.disks:
                page.append(Adw.StatusPage(title="未发现可识别的磁盘", icon_name="drive-harddisk-symbolic"))
            self.controls(page, data, choices, paths)
            focused = None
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
                    icon = disks.VOLUME_ICONS.get(item["state"], "drive-harddisk-symbolic")
                    row.add_prefix(Gtk.Image.new_from_icon_name(icon))
                    group.add(row)
                    if item["path"] == focus:
                        row.add_css_class("accent")
                        focused = row
                    if item["can_mount"] or item["mountpoint"]:
                        label = ("只读预览" if disks.preview_only(item) else
                                 "只读打开" if item["can_mount"] or item["state"] == "readonly" else "打开")
                        self.action(row, label, lambda volume=item: self.browse(volume))
            if matched:
                self.preview(matched)
            elif focused is not None:
                GLib.idle_add(lambda: (focused.grab_focus(), False)[1])

    app = Adw.Application(application_id="os.ming.StoragePlan",
                          flags=Gio.ApplicationFlags.NON_UNIQUE if focus else Gio.ApplicationFlags.DEFAULT_FLAGS)
    app.connect("activate", lambda app: (app.get_active_window() or Manager(app)).present())
    return app.run([sys.argv[0]])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["inventory", "status", "show"], nargs="?", default="show")
    parser.add_argument("--focus")
    args = parser.parse_args()
    if args.action in ("inventory", "status"):
        try:
            print(json.dumps(disks.snapshot().public() if args.action == "inventory" else report(), ensure_ascii=False))
            return 0
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
            print('{"schema":1,"disks":[],"volumes":[],"error":"无法确认磁盘状态"}')
            return 2
    if os.getuid() == 0:
        return 1
    return window(args.focus)


if __name__ == "__main__":
    sys.exit(main())
