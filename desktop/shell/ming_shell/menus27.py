"""Ming 27 开始和电源面板。使用原启动器模型、Session1 能力和确认流程。"""

import ctypes
import os
import time

from gi.repository import Gdk, Gio, GLib, Gtk

from . import dock, launcher, launcher_model, x11
from .desktop import button, icon, map_surface


def text(value, css="", **kwargs):
    widget = Gtk.Label(label=value, **kwargs)
    if css:
        widget.add_css_class(css)
    return widget


def column(gap=0, **kwargs):
    return Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=gap, **kwargs)


def action(glyph, title, callback):
    row = Gtk.Box(spacing=9)
    row.append(icon(glyph, 19))
    row.append(text(title))
    widget = button(row, title, callback)
    widget.add_css_class("action27")
    return widget


def user_name():
    name = GLib.get_real_name()
    return name if name and name != "Unknown" else GLib.get_user_name()


def focus_window(window, restore=False):
    """OR 窗口不经过 WM。关闭时仅当焦点仍属于自己，才交还原应用。"""
    lib = x11._load_xlib()
    if lib is None:
        return
    display = lib.XOpenDisplay(None)
    if not display:
        return
    try:
        lib.XGetInputFocus.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong),
                                        ctypes.POINTER(ctypes.c_int)]
        lib.XSetInputFocus.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int,
                                        ctypes.c_ulong]
        with x11._XErrorTrap(lib, display):
            current = ctypes.c_ulong()
            revert = ctypes.c_int()
            lib.XGetInputFocus(display, ctypes.byref(current), ctypes.byref(revert))
            if restore:
                if current.value == window.ming_xid:
                    target, mode = getattr(window, "previous_focus", (1, 0))
                    lib.XSetInputFocus(display, target, mode, 0)
            elif current.value != window.ming_xid:
                window.previous_focus = (current.value, revert.value)
                lib.XSetInputFocus(display, window.ming_xid, 2, 0)
    finally:
        lib.XCloseDisplay(display)


def present_overlay(window):
    map_surface(window, dock.monitor_geometry(), interactive=True)
    x11.raise_window(window.ming_xid)
    focus_window(window)


def bind_dismiss(window, panel, dismiss):
    def clicked(_gesture, _count, x, y):
        ok, rect = panel.compute_bounds(window)
        if ok and not (rect.get_x() <= x <= rect.get_x() + rect.get_width()
                       and rect.get_y() <= y <= rect.get_y() + rect.get_height()):
            dismiss()

    def key(_keys, code, _keycode, _mods):
        if code == Gdk.KEY_Escape:
            dismiss()
            return True
        return False

    click = Gtk.GestureClick()
    click.connect("pressed", clicked)
    window.add_controller(click)
    keys = Gtk.EventControllerKey()
    keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
    keys.connect("key-pressed", key)
    window.add_controller(keys)
    def close_request(_window):
        dismiss()
        return True

    window.connect("close-request", close_request)


def recent_files():
    """只列出本地且非私有的最近文档，不访问网络文件或虚构示例。"""
    manager = getattr(Gtk, "RecentManager", None)
    settings = Gtk.Settings.get_default()
    if (not manager or not settings or not settings.find_property("gtk-recent-files-enabled")
            or not settings.get_property("gtk-recent-files-enabled")):
        return []
    items = []
    for item in manager.get_default().get_items():
        if len(items) >= 50:
            break
        if item.get_private_hint() or not item.is_local():
            continue
        file = Gio.File.new_for_uri(item.get_uri())
        path = file.get_path()
        if not path or not os.path.isfile(path):
            continue
        modified = item.get_modified()
        if hasattr(modified, "to_unix"):
            modified = modified.to_unix()
        if isinstance(modified, int) and 0 <= modified < 253402300800:
            items.append((modified, item.get_display_name() or file.get_basename(), item.get_uri()))
    return sorted(items, reverse=True)


class StartMenu(launcher.Launcher):
    """沿用应用筛选、键盘选择、D-Bus 可见性状态和启动路径。"""

    def _build_window(self):
        self.owner = self.application.dock
        self.window = Gtk.Window(title="Ming 应用启动器")
        self.window.add_css_class("ming27")
        self.all_apps = False
        self.all_recent = False
        self.documents = []

    def _apply_tokens(self):
        # 和三段栏共用 art27/shell.css。
        return True

    def _build_content(self):
        self.panel = column()
        self.panel.add_css_class("start27")
        self.panel.set_halign(Gtk.Align.START)
        self.panel.set_valign(Gtk.Align.END)
        self.window.set_child(self.panel)
        bind_dismiss(self.window, self.panel, self.hide)
        self.search_entry = Gtk.SearchEntry()
        self.search_entry.set_property("placeholder-text", "搜索应用和最近文件")
        self.search_entry.connect("search-changed", self._on_search_changed)
        self.search_entry.connect("activate", self._activate_search)
        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._navigate)
        self.search_entry.add_controller(keys)
        self.panel.append(self.search_entry)
        self.viewport = Gtk.ScrolledWindow()
        self.viewport.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.panel.append(self.viewport)
        body = column()
        body.add_css_class("start-body")
        self.viewport.set_child(body)
        self.app_heading = text("常用应用", "section", xalign=0, hexpand=True)
        self.apps_link = Gtk.Button(label="全部应用　›")
        self.apps_link.connect("clicked", self._toggle_apps)
        body.append(self._header(self.app_heading, self.apps_link))
        self.flow = Gtk.FlowBox(homogeneous=True, row_spacing=14, column_spacing=4)
        self.flow.set_selection_mode(Gtk.SelectionMode.NONE)
        body.append(self.flow)
        self.empty_label = text("没有匹配的应用", "muted")
        body.append(self.empty_label)
        self.recent = column()
        self.recent.add_css_class("recent27")
        body.append(self.recent)
        self.recent_link = Gtk.Button(label="查看全部　›")
        self.recent_link.connect("clicked", self._toggle_recent)
        self.recent.append(self._header(
            text("最近使用", "section", xalign=0, hexpand=True), self.recent_link))
        self.docs = Gtk.Grid(column_homogeneous=True, column_spacing=12, row_spacing=12)
        self.recent.append(self.docs)
        footer = Gtk.Box(spacing=12)
        footer.add_css_class("start-footer")
        footer.append(icon("avatar", 35))
        user = text(user_name(), xalign=0, hexpand=True, ellipsize=3)
        user.set_max_width_chars(18)
        footer.append(user)
        footer.append(action("lock-keyhole", "锁屏", lambda: self._session("lock")))
        footer.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
        footer.append(action("power", "电源", lambda: self._session(None)))
        self.panel.append(footer)
        self._fit()

    def _fit(self):
        plan = self.owner.plan
        edge = plan.left[0] - self.owner.monitor[0]
        width = min(566, self.owner.monitor[2] - 2 * edge)
        bottom = plan.inset + plan.left[3] + 16
        self.panel.set_margin_start(edge)
        self.panel.set_margin_bottom(bottom)
        self.panel.set_size_request(width, -1)
        height = min(466, self.owner.monitor[3] - bottom - 178)
        self.viewport.set_min_content_height(max(104, height))
        columns = max(2, min(5, (width - 52) // 95))
        self.flow.set_min_children_per_line(1)
        self.flow.set_max_children_per_line(columns)
        self.flow.set_min_children_per_line(columns)
        self.limit = columns * 2

    @staticmethod
    def _header(label, link):
        header = Gtk.Box()
        header.add_css_class("section-row")
        header.append(label)
        header.append(link)
        return header

    def _session(self, key):
        self.hide()
        self.owner.status.open_power(key)

    def _navigate(self, keys, code, keycode, modifiers):
        if code == Gdk.KEY_d and modifiers & Gdk.ModifierType.CONTROL_MASK and self.selected_app:
            return self._pin(self.selected_app.app_id)
        if code in (Gdk.KEY_Up, Gdk.KEY_Down):
            return self._on_key_pressed(keys, code, keycode, modifiers)
        if code in (Gdk.KEY_Left, Gdk.KEY_Right) and not self.search_entry.get_text():
            self._select(self._selected + (1 if code == Gdk.KEY_Right else -1))
            return True
        return False

    def _activate_search(self, entry):
        if entry.get_text() != self._query:
            self._on_search_changed(entry)
        if self.selected_app:
            self.activate_selected()
        elif self.matches:
            self._open_file(self.matches[0][2])

    def _toggle_apps(self, _button):
        self.all_apps = not self.all_apps
        self._render()

    def _toggle_recent(self, _button):
        self.all_recent = not self.all_recent
        self._render_docs()

    def _on_search_changed(self, entry):
        self._query = entry.get_text()
        self._render()

    def refresh_apps(self):
        try:
            self.documents = recent_files()
        except (GLib.Error, OSError, ValueError, TypeError, AttributeError):
            # 最近文件数据库损坏或 GTK 构建未提供该接口时仍应能启动应用。
            self.documents = []
        self._fit()
        result = super().refresh_apps()
        grid = getattr(self.owner.desktop, "grid", None)
        if grid:
            grid.update_catalog(self._entries)
        return result

    def _pin(self, key):
        grid = getattr(self.owner.desktop, "grid", None)
        if not grid:
            return False
        self.hide()
        grid.pin(key)
        return True

    def _render(self):
        # 每次从完整快照检索，避免退格时无法恢复之前被过滤掉的应用。
        apps = launcher_model.build_apps(self._entries, query=self._query)
        self._apps = [app for app in apps if app.can_launch]
        query = self._query.strip()
        self.app_heading.set_text("搜索结果" if query else "全部应用" if self.all_apps else "常用应用")
        self.apps_link.set_visible(not query and len(self._apps) > self.limit)
        self.apps_link.set_label("返回常用" if self.all_apps else "全部应用　›")
        if not query and not self.all_apps:
            pinned = {pair[0]: index for index, pair in enumerate(self.owner._pinned)}
            self._apps.sort(key=lambda app: pinned.get(app.app_id, len(pinned)))
            self._apps = self._apps[:self.limit]
        self.empty_label.set_text("没有匹配的应用")
        super()._render()
        self._render_docs()
        self.viewport.get_vadjustment().set_value(0)

    def _build_row(self, app, index):
        box = column(7)
        art = self.owner.art.get(app.app_id)
        theme = Gtk.IconTheme.get_for_display(Gdk.Display.get_default())
        if art:
            image = icon(art, 50)
        elif app.icon and (theme.has_icon(app.icon) or os.path.isfile(app.icon)):
            image = dock.make_icon(app.icon, 50)
        else:
            image = icon("app-mark", 50)
        box.append(image)
        label = text(app.name, "app-label", ellipsize=3)
        label.set_max_width_chars(8)
        box.append(label)
        widget = button(box, app.name, lambda: self._on_row_clicked(None, index))
        widget.add_css_class("app27")
        grid = getattr(self.owner.desktop, "grid", None)
        if grid:
            from .desktop_grid_gtk import popup
            grid.attach_drag(widget, app.app_id, "launcher", self)
            widget.set_tooltip_text(app.name + " · 拖到桌面或按 Ctrl+D 固定")
            secondary = Gtk.GestureClick(button=3)
            secondary.connect("pressed", lambda *_: popup(widget, [
                ("打开", lambda: self._on_row_clicked(None, index)),
                ("固定到桌面　Ctrl+D", lambda: self._pin(app.app_id))]))
            widget.add_controller(secondary)
            keys = Gtk.EventControllerKey()
            keys.connect("key-pressed", lambda _c, code, _k, state: bool(
                code == Gdk.KEY_d and state & Gdk.ModifierType.CONTROL_MASK and self._pin(app.app_id)))
            widget.add_controller(keys)
        return widget

    def _render_docs(self):
        while self.docs.get_first_child():
            self.docs.remove(self.docs.get_first_child())
        query = self._query.strip().casefold()
        self.matches = [doc for doc in self.documents if query in doc[1].casefold()]
        self.recent.set_visible(not self.all_apps or bool(query))
        self.recent_link.set_visible(len(self.matches) > 4)
        self.recent_link.set_label("收起" if self.all_recent else "查看全部　›")
        if not self.matches:
            self.docs.attach(text("未找到匹配的文件" if query else "暂无最近使用的文件", "muted",
                                  xalign=0), 0, 0, 2, 1)
        for index, (stamp, name, uri) in enumerate(
                self.matches if self.all_recent else self.matches[:4]):
            row = Gtk.Box(spacing=11)
            art = "app-photo" if name.lower().endswith((".jpg", ".png", ".jpeg")) else "app-note"
            row.append(icon(art, 36))
            labels = column(2)
            title = text(name, xalign=0, ellipsize=3)
            title.set_max_width_chars(15)
            labels.append(title)
            labels.append(text(time.strftime("%m 月 %d 日 %H:%M", time.localtime(stamp)),
                               "muted", xalign=0))
            row.append(labels)
            self.docs.attach(button(row, name, lambda u=uri: self._open_file(u)),
                             index % 2, index // 2, 1, 1)

    def _open_file(self, uri):
        try:
            if Gio.AppInfo.launch_default_for_uri(uri, None):
                self.hide()
        except GLib.Error:
            self.empty_label.set_text("无法打开此文件，请检查默认应用")
            self.empty_label.set_visible(True)

    def _present_window(self):
        self.owner.status.close_power()
        self.owner.status.center.popdown()
        self.owner.status.history.popdown()
        present_overlay(self.window)
        self._override_redirect = True
        return True

    def _unpresent_window(self):
        if self.window and self.window.get_mapped():
            focus_window(self.window, restore=True)
        return super()._unpresent_window()

    def stop(self):
        if self.window:
            self._unpresent_window()
            self.window.destroy()
        return True


class PowerPanel:
    """单一电源面板。菜单项和二次确认沿用 TopBar 的 Session1 分派。"""

    def __init__(self, status):
        self.status = status
        self.window = Gtk.Window(title="Ming 电源与会话")
        self.window.add_css_class("ming27")
        self.window.add_css_class("power-veil")
        panel = column(11, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        panel.add_css_class("power-panel")
        self.window.set_child(panel)
        bind_dismiss(self.window, panel, self.close)
        panel.append(icon("avatar", 62))
        panel.append(text("电源与会话", "power-title"))
        reminder = text(user_name() + "，注销、重启或关机前，请先保存正在编辑的文件。",
                        "power-hint", ellipsize=3)
        reminder.set_max_width_chars(42)
        panel.append(reminder)
        actions = Gtk.Box(homogeneous=True)
        actions.add_css_class("power-actions")
        status._menu_box = actions
        for key, glyph, label in (
                ("lock", "lock-keyhole", "锁屏"), ("logout", "log-out", "注销"),
                ("suspend", "moon", "睡眠"), ("hibernate", "moon", "休眠"),
                ("reboot", "rotate-cw", "重启"), ("shutdown", "power-light", "关机")):
            col = column(13)
            orb = icon(glyph, 36)
            orb.set_halign(Gtk.Align.CENTER)
            orb.add_css_class("orb")
            if key == "shutdown":
                orb.add_css_class("shutdown")
            col.append(orb)
            col.append(text(label))
            widget = button(col, label, lambda k=key: status._on_menu_clicked(k))
            widget.set_sensitive(False)
            status._menu_buttons[key] = widget
            actions.append(widget)
        panel.append(actions)
        status._reason_label = text("", "power-hint", wrap=True, visible=False)
        status._reason_label.set_max_width_chars(38)
        panel.append(status._reason_label)
        status._confirm_box = column(18, visible=False)
        status._confirm_box.add_css_class("power-actions")
        status._confirm_label = text("", "heading")
        status._confirm_box.append(status._confirm_label)
        confirm = Gtk.Button(label="确认", halign=Gtk.Align.CENTER)
        confirm.add_css_class("confirm27")
        confirm.connect("clicked", status._on_confirm_ok)
        status._confirm_ok_button = confirm
        status._confirm_box.append(confirm)
        panel.append(status._confirm_box)
        self.cancel = Gtk.Button(label="取消", halign=Gtk.Align.CENTER)
        self.cancel.add_css_class("cancel27")
        self.cancel.connect("clicked", self._cancel)
        panel.append(self.cancel)

    def _cancel(self, _button):
        if self.status._pending_item:
            self.status._show_confirm(None)
        else:
            self.close()

    def show(self, key=None):
        status = self.status
        status.center.popdown()
        status.history.popdown()
        menu = status.owner.application.launcher
        if menu and menu.visible:
            menu.hide()
        status._show_confirm(None)
        if status._snapshot:
            status.apply_menu(status._snapshot.menu)
        width = dock.monitor_geometry()[2]
        self.window.get_child().set_size_request(min(780, width - 32), -1)
        compact = width < 800
        (self.window.add_css_class if compact else self.window.remove_css_class)("compact")
        present_overlay(self.window)
        self.cancel.grab_focus()
        if key:
            status._on_menu_clicked(key)

    def close(self):
        self.status._show_confirm(None)
        if self.window.get_mapped():
            focus_window(self.window, restore=True)
        self.window.set_visible(False)
