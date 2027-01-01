#!/usr/bin/python3 -I
"""Manage application permissions as the signed-in desktop user."""
import importlib.util
from datetime import datetime
import os
from pathlib import Path
import sys
import threading

import gi
gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, Gio, GLib, Gtk

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE if HERE.name == "assets" else Path("/usr/local/lib/ming-os")))
import ming_permissions27 as access
import ming_portal27 as sandbox

FOLDER_NAMES = dict(zip(sandbox.FILES, ("文档", "下载", "图片", "视频", "音乐", "桌面")))


def installed():
    native = {key: name for key, (name, _) in access.NATIVE.items()
              if Path("/usr/local/bin", key).is_file()}
    error = None
    try:
        packaged = sandbox.applications()
    except (OSError, ValueError, GLib.Error):
        packaged = {}
        error = "Flatpak 暂时不可用"
    others = {}
    for entry in Gio.AppInfo.get_all():
        key = entry.get_id()
        if not key or not key.endswith(".desktop") or not entry.should_show():
            continue
        stem = key[:-8]
        if stem not in native and stem not in packaged:
            others[stem] = entry.get_display_name()
    return [(kind, key, title) for kind, items in (("native", native), ("flatpak", packaged), ("ordinary", others))
            for key, title in sorted(items.items(), key=lambda item: item[1].casefold())], error


def inspect_application(kind, key):
    state = access.read()
    report = {"events": state["events"]}
    if kind == "native":
        report["rules"] = {item: access.rule(state, key, item) for item in access.NATIVE[key][1]}
    if kind != "flatpak":
        return report
    report["policy"] = sandbox.effective(key)
    report["portal"] = {}
    report["supported"] = set()
    try:
        portal = sandbox.Portal()
    except Exception:
        return report
    try:
        try:
            report["supported"] = portal.available()
        except Exception:
            # Introspection and the existing consent database are independent.
            pass
        for item in sandbox.PORTALS:
            try:
                report["portal"][item] = portal.get(key, item)
            except Exception:
                continue
        try:
            report["documents"] = portal.documents(key)
        except Exception:
            pass
    finally:
        portal.close()
    return report


def action(title, callback, *, danger=False):
    button = Gtk.Button(label=title, valign=Gtk.Align.CENTER)
    if danger:
        button.add_css_class("destructive-action")
    button.connect("clicked", lambda *_: callback())
    return button


def row(title, subtitle, control=None):
    view = Adw.ActionRow(title=title, subtitle=subtitle, use_markup=False)
    if control:
        view.add_suffix(control)
    return view


class Center(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="应用权限", default_width=740, default_height=630)
        self.toasts = Adw.ToastOverlay()
        self.set_content(self.toasts)
        frame = Adw.ToolbarView()
        header = Adw.HeaderBar()
        try:
            spec = importlib.util.spec_from_file_location(
                "ming_window_controls", "/usr/local/lib/ming-os/ming-cursors27/window_controls.py")
            csd = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(csd)
            csd.attach(self, header)
        except (ImportError, OSError, AttributeError, TypeError):
            pass
        self.refresh = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="重新检查应用权限")
        self.refresh.connect("clicked", lambda *_: self.reload())
        header.pack_end(self.refresh)
        self.spinner = Gtk.Spinner()
        header.pack_start(self.spinner)
        frame.add_top_bar(header)
        self.toasts.set_child(frame)
        scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        frame.set_content(scroll)
        clamp = Adw.Clamp(maximum_size=700, tightening_threshold=500)
        scroll.set_child(clamp)
        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18, margin_start=20,
                           margin_end=20, margin_bottom=26, margin_top=12)
        clamp.set_child(self.box)
        self.picker = Gtk.DropDown(hexpand=True, enable_search=True)
        self.picker.update_property([Gtk.AccessibleProperty.LABEL], ["选择应用"])
        self.box.append(self.picker)
        self.body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        self.box.append(self.body)
        self.entries = []
        self.selected = None
        self.picker.connect("notify::selected", self.select)
        self.reload()

    def toast(self, message):
        self.toasts.add_toast(Adw.Toast.new(message))

    def task(self, work, then, retry=None):
        self.spinner.start()
        self.box.set_sensitive(False)
        self.refresh.set_sensitive(False)

        def finish(result, error):
            self.spinner.stop()
            self.box.set_sensitive(True)
            self.refresh.set_sensitive(True)
            if error:
                self.toast(error)
                if retry:
                    retry()
            else:
                then(result)
            return GLib.SOURCE_REMOVE

        def background():
            try:
                value = work()
            except Exception:
                GLib.idle_add(finish, None, "未能确认权限状态。请重新检查应用和桌面服务。")
            else:
                GLib.idle_add(finish, value, None)

        threading.Thread(target=background, daemon=True).start()

    def reload(self):
        def populate(result):
            entries, warning = result
            if warning:
                self.toast(warning)
            self.entries = []
            labels = {"native": "Ming OS", "flatpak": "Flatpak", "ordinary": "常规应用"}
            names = [f"{name}  ·  {labels[kind]}" + (f"  ·  {key}" if kind == "flatpak" else "")
                     for kind, key, name in entries]
            self.picker.set_model(Gtk.StringList.new(names))
            self.picker.set_selected(next((i for i, entry in enumerate(entries) if entry == self.selected), 0))
            self.entries = entries
            self.select()
        self.task(installed, populate)

    def select(self, *_):
        while self.body.get_first_child():
            self.body.remove(self.body.get_first_child())
        index = self.picker.get_selected()
        if index >= len(self.entries):
            return
        self.selected = self.entries[index]
        kind, key, _ = self.selected
        self.task(lambda: inspect_application(kind, key), self.show_report)

    def confirm(self, title, detail, change):
        dialog = Adw.AlertDialog(heading=title, body=detail)
        dialog.add_response("cancel", "取消")
        dialog.add_response("apply", "确认更改")
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")

        def answered(_, response):
            if response == "apply":
                self.task(change, lambda _: self.select(), self.select)
            else:
                self.select()
        dialog.connect("response", answered)
        dialog.present(self)

    def group(self, title, note=""):
        group = Adw.PreferencesGroup(title=title, description=note)
        self.body.append(group)
        return group

    def options(self, group, resource, current, values, detail, change):
        names = {"ask": "每次询问", "allow": "允许", "deny": "拒绝", "reset": "系统默认"}
        choices = tuple(values)
        menu = Gtk.DropDown.new_from_strings([names[key] for key in choices])
        menu.update_property([Gtk.AccessibleProperty.LABEL], [access.TITLES[resource]])
        menu.set_selected(choices.index(current))

        def changed(widget, *_):
            key = choices[widget.get_selected()]
            if current != key:
                self.confirm(f"{names[key]} · {access.TITLES[resource]}", detail, lambda: change(key))

        menu.connect("notify::selected", changed)
        title = access.TITLES[resource]
        group.add(row(title, detail, menu))

    def show_report(self, status):
        kind, key, title = self.selected
        if kind == "ordinary":
            self.group("常规桌面应用").add(row(title, "此中心不能单独阻止这个应用访问设备、屏幕、文件或网络，也无法监控其后台活动。请在应用内调整，或选择受沙盒管理的版本。"))
        elif kind == "native":
            group = self.group("使用时授权", "仅管理此应用接入的功能。撤回后将停止进行中的录制或共享。")
            for resource, value in status["rules"].items():
                self.options(group, resource, value["decision"], ("ask", "allow", "deny"),
                             access.NATIVE[key][1][resource],
                             lambda answer, r=resource, old=value: access.set_access(key, r, answer, previous=old))
        else:
            self.show_sandbox(key, status)
        changes = self.group("最近的权限记录", "仅记录本中心和接入应用的授权请求与调整，无法追踪所有访问。全机当前账户最多保留 128 条。")
        events = [event for event in reversed(status["events"]) if event[1] == key]
        for stamp, _, resource, event in events[:12]:
            changes.add(row(f"{access.TITLES[resource]} · {access.ACTIONS[event]}",
                            datetime.fromtimestamp(stamp).strftime("%Y-%m-%d  %H:%M:%S")))
        if not events:
            changes.add(row("暂无记录", "仅记录通过此中心和已接入应用处理的请求。"))
        if status["events"]:
            changes.add(row("清空所有应用的记录", "保留当前权限设置。", action(
                "清空", lambda: self.confirm("清空权限记录", "所有应用的本机权限历史将被清空。", access.clear_events))))

    def show_sandbox(self, key, status):
        policy = status["policy"]
        group = self.group("Flatpak 沙盒", f"{key} · 关闭此应用所有窗口和后台进程，重新打开后生效。")
        for label, (section, token, _, _) in sandbox.STATIC.items():
            detail = ("控制是否共享主机网络，无法拦截其他服务代发的请求。" if label == "network" else
                      "控制 PulseAudio 声音服务。拒绝会同时影响此应用的声音输入与播放。")
            value = "allow" if token in policy[section] else "deny"
            self.options(group, label, value, ("deny", "allow"), detail,
                         lambda answer, item=label: sandbox.set_static(key, item, answer == "allow", previous=policy))
        if "all" in policy["devices"] or {"x11", "fallback-x11"}.intersection(policy["sockets"]):
            group.add(row("其他直接访问", "应用获准使用设备或 X11，门户规则无法限制这些直接访问。"))
        group = self.group("通过系统门户访问", "仅适用于经由门户的新请求。恢复默认后由系统决定，可能不再询问。请在应用中结束现有会话。")
        group.add(row("屏幕录制", "使用时在系统对话框选择共享内容，结束共享请关闭会话。"
                      if "screen" in status["supported"] else "未检测到录屏门户。无法在此限制应用直接读取 X11 屏幕。"))
        for resource in sandbox.PORTALS:
            if resource not in status["portal"]:
                group.add(row(access.TITLES[resource], "无法读取门户记录，未更改授权。"))
                continue
            values = status["portal"][resource]
            current = sandbox.portal_decision(resource, values)
            if current is None:
                group.add(row(access.TITLES[resource], "无法识别已有的授权记录，已保留原值。"))
                continue
            if resource not in status["supported"]:
                saved = {"reset": "无单独记录", "ask": "询问", "allow": "允许", "deny": "拒绝"}[current]
                group.add(row(access.TITLES[resource], f"未检测到此门户，无法确认是否生效。已存规则为「{saved}」。"))
                continue
            detail = {"camera": "摄像头请求", "microphone": "设备门户中的麦克风请求",
                      "location": "定位授权与精度", "background": "没有可见窗口时的运行请求",
                      "notifications": "通过通知门户发送消息"}[resource]
            if resource == "location":
                if current == "allow":
                    detail += " · " + sandbox.ACCURACY[values[0]]
                    group.add(row("定位", detail, action("撤回", lambda old=values: self.confirm(
                        "撤回定位授权", "停止后续定位请求。", lambda: self.portal_change(key, "location", "deny", old)))))
                    continue
                choices = ("reset", "deny")
            else:
                choices = ("reset", "allow", "deny")
                if current == "ask":
                    choices += ("ask",)
            self.options(group, resource, current, choices, detail,
                         lambda answer, item=resource, old=values: self.portal_change(key, item, answer, old))
        group = self.group("文件与目录", "移除一条授权只影响对应范围。其他共享目录和已经打开的文件需分别检查。")
        for value in policy["filesystems"]:
            folder = value.split(":", 1)[0]
            button = None
            if folder in FOLDER_NAMES:
                def revoke(folder=folder):
                    self.confirm("撤回目录授权", "下次开启时生效。", lambda: sandbox.revoke_folder(key, folder, previous=policy))
                button = action("撤回", revoke)
            group.add(row(FOLDER_NAMES.get(folder, "其他目录"), value, button))
        for doc, path in status.get("documents", {}).items():
            def remove(doc=doc, path=path):
                self.confirm("撤回文件授权", "保留文件内容。", lambda: self.drop_document(key, doc, path))
            group.add(row(Path(path).name, path, action("撤回", remove)))
        if "documents" not in status:
            group.add(row("无法核实单独共享的文件", "未能读取文档门户，请稍后刷新。"))
        elif not policy["filesystems"] and not status["documents"]:
            group.add(row("尚未发现已共享的目录或文件", "应用私有数据和运行时目录单独管理。"))

    @staticmethod
    def portal_change(key, item, decision, previous):
        portal = sandbox.Portal()
        try:
            portal.change(key, item, "ask" if decision == "reset" else decision, previous=previous)
        finally:
            portal.close()

    @staticmethod
    def drop_document(key, doc, path):
        portal = sandbox.Portal()
        try:
            portal.revoke(key, doc, path)
        finally:
            portal.close()


def main():
    if os.getuid() == 0 or os.getuid() != os.geteuid():
        return 1
    app = Adw.Application(application_id="os.ming.Permissions")
    app.connect("activate", lambda client: (client.get_active_window() or Center(client)).present())
    return app.run([sys.argv[0]])


if __name__ == "__main__":
    raise SystemExit(main())
