"""Ming 27 开始和电源面板。使用原启动器模型、Session1 能力和确认流程。"""

import ctypes
import os
import time

from gi.repository import Gdk, Gio, GLib, Gtk

from . import catalog27, dock, dock_model, launcher, launcher_model, x11
from .desktop import button, icon, map_surface, position


def _clear_fade(widget, *, remove=True):
    """Popover 隐藏时可能仍在共享时钟上收到回调，不能只等下一次打开。"""
    previous = getattr(widget, "_fade", None)
    if isinstance(previous, int) and previous:
        widget._fade = None
        if remove:
            widget.remove_tick_callback(previous)
        settings, signal = widget._fade_preference
        widget._fade_preference = None
        settings.disconnect(signal)


def fade_in(widget, owner):
    """跟随 GTK 帧时钟；焦点和点击立即生效，重复打开不会叠加计时器。"""
    initial = widget.get_opacity() if getattr(widget, "_fade", None) else .35
    _clear_fade(widget)
    settings = widget.get_settings()

    def opaque():
        return owner.reduced or getattr(owner, "glass_mode", None) == "solid"

    if opaque() or not widget.get_mapped() or not settings.get_property("gtk-enable-animations"):
        widget.set_opacity(1)
        return
    if not getattr(widget, "_fade_unmap", None):
        widget._fade_unmap = widget.connect("unmap", _clear_fade)
    start = GLib.get_monotonic_time()
    widget.set_opacity(initial)

    def preference_changed(settings, _property):
        if not settings.get_property("gtk-enable-animations"):
            _clear_fade(widget)
            widget.set_opacity(1)

    def frame(widget, clock):
        if widget._fade != handle:
            return False
        if not widget.get_mapped():
            _clear_fade(widget, remove=False)
            return False
        elapsed = max(0, clock.get_frame_time() - start)
        progress = min(1, elapsed / 150000) if not opaque() else 1
        widget.set_opacity(1 - (1 - initial) * (1 - progress) ** 3)
        if widget._fade != handle:
            return False
        if progress == 1:
            _clear_fade(widget, remove=False)
            return False
        return True

    signal = settings.connect("notify::gtk-enable-animations", preference_changed)
    widget._fade_preference = (settings, signal)
    widget._fade = handle = widget.add_tick_callback(frame)


def text(value, css="", **kwargs):
    widget = Gtk.Label(label=value, **kwargs)
    if css:
        widget.add_css_class(css)
    return widget


def column(gap=0, **kwargs):
    return Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=gap, **kwargs)


def avatar(size):
    frame = Gtk.Box(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
    frame.add_css_class("avatar27")
    frame.set_overflow(Gtk.Overflow.HIDDEN)
    frame.append(icon("avatar", size))
    return frame


def link_button(label, callback):
    row = Gtk.Box(spacing=6)
    row.append(text(label))
    row.append(icon("chevron-right", 15))
    return button(row, label, callback)


def set_link(widget, label, forward):
    widget.get_child().get_first_child().set_text(label)
    widget.get_child().get_last_child().set_visible(forward)
    widget.set_tooltip_text(label)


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


def bind_dismiss(window, panel, dismiss, composing=lambda: False):
    def clicked(_gesture, _count, x, y):
        ok, rect = panel.compute_bounds(window)
        if ok and not (rect.get_x() <= x <= rect.get_x() + rect.get_width()
                       and rect.get_y() <= y <= rect.get_y() + rect.get_height()):
            dismiss()

    def key(_keys, code, _keycode, _mods):
        if code == Gdk.KEY_Escape and not composing():
            focus = window.get_focus()
            if focus and focus.get_ancestor(Gtk.Popover):
                return False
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


SETTINGS_ROUTES = (
    ("energy", "电源与电池", ("电池", "电量", "充电", "续航", "节能", "电源模式", "电池健康", "battery")),
    ("time", "日期与时间", ("日期", "时间", "校时", "时钟", "时区")),
    ("levels", "声音与亮度", ("声音", "音量", "亮度", "静音", "耳机", "背光")),
    ("network", "网络与蓝牙", ("网络", "蓝牙", "wifi", "wi-fi", "无线网络")),
    ("display", "显示与无障碍", ("显示", "屏幕", "分辨率", "缩放", "无障碍")),
    ("appearance", "外观与指针", ("外观", "主题", "壁纸", "指针")),
    ("ime", "输入法", ("拼音", "rime", "候选词", "输入法设置")),
    ("update", "系统更新", ("更新", "检查更新", "升级")),
)


def settings_result(entry, query):
    needle = query.strip().casefold()
    for page, title, aliases in SETTINGS_ROUTES:
        if needle == title or needle in aliases:
            if page == "ime" and os.access("/usr/local/bin/ming-ime", os.X_OK):
                argv = ["/usr/local/bin/ming-ime"]
            elif entry and entry.exec_argv:
                argv = [*entry.exec_argv, "--page", page]
            else:
                return None
            return launcher_model.LauncherApp(app_id="settings:" + page, name=title, exec_argv=argv)


class StartMenu(launcher.Launcher):
    """沿用应用筛选、键盘选择、D-Bus 可见性状态和启动路径。"""

    def _build_window(self):
        self.owner = self.application.dock
        self.window = Gtk.Window(title="Ming 应用启动器")
        self.window.add_css_class("ming27")
        self.all_apps = False
        self.all_recent = False
        self.documents = []
        self.preedit = self.confirming = False
        self._catalog = []
        self._checked_at = time.monotonic()
        self._snapshot = None

    def _apply_tokens(self):
        # 和三段栏共用 art27/shell.css。
        return True

    def _build_content(self):
        self.panel = column()
        self.panel.add_css_class("start27")
        self.panel.set_halign(Gtk.Align.START)
        self.panel.set_valign(Gtk.Align.END)
        self.window.set_child(self.panel)
        bind_dismiss(self.window, self.panel, self.hide, lambda: self.preedit)
        self.search_area = Gtk.Box()
        self.search_area.set_margin_start(22)
        self.search_area.set_margin_end(22)
        self.search_area.set_margin_top(22)
        # 独立于滚动内容，避免半行文字贴在搜索框的焦点环上。
        self.search_area.set_margin_bottom(8)
        self.search_entry = Gtk.SearchEntry()
        self.search_entry.add_css_class("start-search")
        self.search_entry.set_hexpand(True)
        self.search_entry.set_property("placeholder-text", "搜索应用、文件和设置")
        if self.search_entry.find_property("search-delay"):
            self.search_entry.set_property("search-delay", 45)
        # Gtk.SearchEntry 的 IM 上下文属于内部 Gtk.Text。预编辑文本不参与检索。
        delegate = self.search_entry.get_delegate()
        if delegate is not None:
            delegate.connect("preedit-changed", self._preedit_changed)
        self.search_entry.connect("search-changed", self._on_search_changed)
        self.search_entry.connect("activate", self._activate_search)
        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._navigate)
        self.search_entry.add_controller(keys)
        # The shortcut is a hint for the empty field only. Keep it out of
        # the entry's input area, allocation and keyboard focus chain.
        entry_wrap = Gtk.Overlay(hexpand=True)
        entry_wrap.set_child(self.search_entry)
        self.search_hint = text("Super + 空格", "start-key", can_target=False,
                                halign=Gtk.Align.END, valign=Gtk.Align.CENTER, margin_end=14)
        entry_wrap.add_overlay(self.search_hint)
        self.search_entry.connect("changed", self._sync_hint)
        self.search_area.append(entry_wrap)
        self.panel.append(self.search_area)
        self.viewport = Gtk.ScrolledWindow()
        self.viewport.set_policy(Gtk.PolicyType.EXTERNAL, Gtk.PolicyType.AUTOMATIC)
        self.panel.append(self.viewport)
        self.body = body = column()
        body.add_css_class("start-body")
        self.viewport.set_child(body)
        self.app_heading = text("常用应用", "section", xalign=0, hexpand=True)
        self.apps_link = link_button("全部应用", self._toggle_apps)
        self.search_link = link_button("智能搜索", self._search_more)
        self.search_link.set_tooltip_text("将当前关键词传给本机智能搜索")
        links = Gtk.Box()
        links.append(self.apps_link)
        links.append(self.search_link)
        headings = Gtk.Box(hexpand=True)
        headings.append(self.app_heading)
        self.category = Gtk.DropDown.new_from_strings(launcher_model.CATEGORY_NAMES)
        self.category.set_tooltip_text("按类别浏览应用 · Ctrl+1 至 Ctrl+9")
        self.category.add_css_class("app-category")
        self.category.set_visible(False)
        self.category.connect("notify::selected", self._category_changed)
        headings.append(self.category)
        body.append(self._header(headings, links))
        self.flow = Gtk.FlowBox(homogeneous=True, row_spacing=8, column_spacing=4)
        self.flow.set_selection_mode(Gtk.SelectionMode.NONE)
        body.append(self.flow)
        self.empty_label = text("没有匹配的应用", "muted", wrap=True, xalign=0)
        body.append(self.empty_label)
        self.recent = column()
        self.recent.add_css_class("recent27")
        body.append(self.recent)
        self.recent_link = link_button("查看全部", self._toggle_recent)
        self.recent.append(self._header(
            text("最近使用", "section", xalign=0, hexpand=True), self.recent_link))
        self.docs = Gtk.Grid(column_homogeneous=True, column_spacing=12, row_spacing=12)
        self.recent.append(self.docs)
        self.footer = footer = Gtk.Box(spacing=10)
        footer.add_css_class("start-footer")
        footer.append(avatar(32))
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
        width, bottom = plan.panel_width, plan.panel_bottom
        self.panel.set_margin_start(plan.panel_left)
        self.panel.set_margin_bottom(bottom)
        self.panel.set_size_request(width, -1)
        self._sync_hint()
        fixed = sum(widget.measure(Gtk.Orientation.VERTICAL, width)[1]
                    for widget in (self.search_area, self.footer))
        height = min(416, self.owner.monitor[3] - bottom - fixed - 22)
        self.viewport.set_min_content_height(max(56, height))
        cell = round(94 * plan.text_scale)
        columns = max(2, min(5, (width - 46) // cell))
        self.flow.set_min_children_per_line(1)
        self.flow.set_max_children_per_line(columns)
        self.flow.set_min_children_per_line(columns)
        self.limit = columns * 2
        self.doc_columns = 2 if width >= 452 else 1

    def refit(self):
        self._fit()
        self._render()
        position(self.window, self.owner.monitor)

    def _preedit_changed(self, _text, composing):
        self.preedit = bool(composing)
        self._sync_hint()

    def _sync_hint(self, *_):
        # Hide before Gtk.SearchEntry's debounced search-changed. Otherwise
        # the trailing hint can cover the first paste or an IME composition.
        plan = self.owner.plan
        self.search_hint.set_visible(bool(plan.panel_width >= 460 and plan.text_scale <= 1.25
                                         and not self.preedit and not self.search_entry.get_text()))

    def _search_more(self):
        query = self.search_entry.get_text().strip()
        if query and not self.preedit and dock.launch_argv(["/usr/local/bin/ming-search", "--query", query]):
            self.hide()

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
        self.confirming = self.preedit and code in (Gdk.KEY_Return, Gdk.KEY_KP_Enter)
        if self.preedit:
            return False
        if (modifiers & Gdk.ModifierType.CONTROL_MASK and Gdk.KEY_1 <= code <= Gdk.KEY_9
                and not self.search_entry.get_text()):
            self.all_apps = True
            index = code - Gdk.KEY_1
            if self.category.get_selected() == index:
                self._render()
            else:
                self.category.set_selected(index)
            return True
        if code == Gdk.KEY_Menu or (code == Gdk.KEY_F10 and modifiers & Gdk.ModifierType.SHIFT_MASK):
            app = self.selected_app
            if app and not app.app_id.startswith("settings:"):
                self._row_menu(self._rows[self._selected], app, self._selected)
                return True
        if code == Gdk.KEY_d and modifiers & Gdk.ModifierType.CONTROL_MASK and self.selected_app:
            return self._pin(self.selected_app.app_id)
        if code in (Gdk.KEY_Up, Gdk.KEY_Down) and self.search_entry.get_text():
            # 有查询时左右键留给插入点，上下键依次遍历结果，避免跳过同排应用。
            self._select(self._selected + (1 if code == Gdk.KEY_Down else -1))
            return True
        if code in (Gdk.KEY_Up, Gdk.KEY_Down) or (
                code in (Gdk.KEY_Home, Gdk.KEY_End) and not self.search_entry.get_text()):
            return self._on_key_pressed(keys, code, keycode, modifiers)
        if code in (Gdk.KEY_Left, Gdk.KEY_Right) and not self.search_entry.get_text():
            self._select(self._selected + (1 if code == Gdk.KEY_Right else -1))
            return True
        return False

    def _select(self, index):
        super()._select(index)
        if 0 <= self._selected < len(self._rows):
            ok, rect = self._rows[self._selected].compute_bounds(self.body)
            if ok:
                self.viewport.get_vadjustment().clamp_page(
                    rect.get_y(), rect.get_y() + rect.get_height())

    def _activate_search(self, entry):
        if self.preedit or self.confirming:
            return
        if entry.get_text() != self._query:
            self._on_search_changed(entry)
        if self.selected_app:
            self.activate_selected()
        elif self.matches:
            self._open_file(self.matches[0][2])

    def _category_changed(self, *_):
        if self.all_apps:
            self._render()

    def _toggle_apps(self):
        self.all_apps = not self.all_apps
        if not self.all_apps:
            self.category.set_selected(0)
        self._render()
        self._focus_search()

    def _toggle_recent(self):
        self.all_recent = not self.all_recent
        self._render_docs()

    def _on_search_changed(self, entry):
        if self.preedit:
            return
        self._query = entry.get_text()
        self._render()

    def refresh_apps(self):
        try:
            self.documents = recent_files()
        except (GLib.Error, OSError, ValueError, TypeError, AttributeError):
            # 最近文件数据库损坏或 GTK 构建未提供该接口时仍应能启动应用。
            self.documents = []
        self._fit()
        if self._entries_provider is not None:
            self._set_snapshot(list(self._entries_provider()))
        elif self._snapshot is not self.owner._entries:
            self._set_snapshot(self.owner._entries)
        elif time.monotonic() - self._checked_at >= 60:
            # A stale or unsupported directory monitor cannot block menu opening.
            self._checked_at = time.monotonic()
            self.owner.catalog_watch.request()
        return self._catalog

    def _set_snapshot(self, entries):
        self._entries = self._snapshot = entries
        self._catalog = launcher_model.build_apps(entries)
        self._checked_at = time.monotonic()

    def replace_catalog(self, entries):
        if self._entries_provider is not None or not self._built:
            return
        self._set_snapshot(entries)
        if self.visible:
            previous = self.selected_app
            offset = self.viewport.get_vadjustment().get_value()
            self._render()
            if previous:
                index = next((n for n, app in enumerate(self._apps)
                              if app.app_id == previous.app_id), None)
                if index is not None:
                    self._select(index)
                    self.viewport.get_vadjustment().set_value(offset)

    def activate_selected(self):
        app = self.selected_app
        if self._launcher is not None or not app or app.app_id.startswith("settings:"):
            return super().activate_selected()
        if catalog27.launch(app):
            GLib.idle_add(self._hide_after_launch)
            return True
        self.empty_label.set_text("应用已更改或无法启动，请重新选择")
        self.empty_label.set_visible(True)
        self.owner.catalog_watch.request()
        return False

    def _pin(self, key):
        grid = getattr(self.owner.desktop, "grid", None)
        if not grid or key.startswith("settings:"):
            return False
        self.hide()
        grid.pin(key)
        return True

    def _render(self):
        # 每次从完整快照检索，避免退格时无法恢复之前被过滤掉的应用。
        query = self._query.strip()
        self._apps = launcher_model.filter_apps(self._catalog, query) if query else list(self._catalog)
        route = settings_result(self.owner.apps.get("settings"), query) if query else None
        if route:
            self._apps.insert(0, route)
        self.app_heading.set_text("搜索结果" if query else "全部应用" if self.all_apps else "常用应用")
        grouped = self.all_apps and not query
        self.category.set_visible(grouped)
        self.app_heading.set_visible(not grouped)
        selected = self.category.get_selected()
        if grouped and 0 < selected < len(launcher_model.CATEGORY_NAMES):
            label = launcher_model.CATEGORY_NAMES[selected]
            self._apps = [a for a in self._apps if a.category == label]
        self.apps_link.set_visible(not query and (self.all_apps or bool(self._apps)))
        set_link(self.apps_link, "返回常用" if self.all_apps else "全部应用", not self.all_apps)
        self.search_link.set_visible(bool(query and os.access("/usr/local/bin/ming-search", os.X_OK)))
        if not query and not self.all_apps:
            pinned = {pair[0]: index for index, pair in enumerate(self.owner._pinned)}
            # Only fill unused cells after user pins. Desktop helpers
            # remain accessible from All Apps and normal search.
            self._apps = launcher_model.frequent_apps(self._apps, pinned)
            self._apps = self._apps[:self.limit]
        self.empty_label.set_text("没有匹配的应用" if query else
                                  "此类别还没有应用" if grouped and selected else "暂无可用应用")
        super()._render()
        self._render_docs()
        self.viewport.get_vadjustment().set_value(0)

    def _manage(self, app, action):
        owner = self.owner
        current = owner._pinned
        ids = [key for key, _ in current]
        if action == "pin":
            updated = dock_model.pin_item(current, app)
        elif action == "unpin":
            updated = dock_model.unpin_item(current, app.app_id)
        elif action in ("earlier", "later") and app.app_id in ids:
            index = ids.index(app.app_id)
            offset = -1 if action == "earlier" else 1
            if not 0 <= index + offset < len(ids):
                return
            updated = list(current)
            updated.insert(index + offset, updated.pop(index))
        else:
            return
        if updated == current:
            return
        owner._pinned = updated
        owner._persist_pinned()
        owner.refresh()
        self._render()
        self._focus_search()
        for index, candidate in enumerate(self._apps):
            if candidate.app_id == app.app_id:
                self._select(index)
                break

    def _row_menu(self, widget, app, index):
        from .desktop_grid_gtk import popup
        def open_selected():
            if index < len(self._apps) and self._apps[index] is app:
                self._on_row_clicked(None, index)

        actions = [("打开", open_selected)]
        if getattr(self.owner.desktop, "grid", None):
            actions.append(("固定到桌面　Ctrl+D", lambda: self._pin(app.app_id)))
        ids = [key for key, _ in self.owner._pinned]
        if app.app_id in ids:
            actions.append(("从任务栏取消固定", lambda: self._manage(app, "unpin")))
            if ids.index(app.app_id):
                actions.append(("在任务栏左移", lambda: self._manage(app, "earlier")))
            if ids[-1] != app.app_id:
                actions.append(("在任务栏右移", lambda: self._manage(app, "later")))
        elif app.app_id not in dock_model.UNREMOVABLE_APP_IDS:
            actions.append(("固定到任务栏", lambda: self._manage(app, "pin")))
        popup(widget, actions)

    def _build_row(self, app, index):
        box = column(5, valign=Gtk.Align.START)
        route = app.app_id.startswith("settings:")
        art = "app-settings" if route else self.owner.art.get(app.app_id)
        theme = Gtk.IconTheme.get_for_display(Gdk.Display.get_default())
        if art:
            image = icon(art, 44)
        elif app.icon and (os.path.isfile(app.icon) if os.path.isabs(app.icon) else theme.has_icon(app.icon)):
            image = dock.make_icon(app.icon, 44)
        else:
            image = icon("app-mark", 44)
        box.append(image)
        title = app.name
        if not self._query and not self.all_apps:
            title = launcher_model.frequent_caption(app)
        label = text(title, "app-label", wrap=True, wrap_mode=2, lines=2, ellipsize=3,
                     justify=Gtk.Justification.CENTER)
        label.set_max_width_chars(10)
        box.append(label)
        widget = button(box, app.name, lambda: self._on_row_clicked(None, index))
        widget.add_css_class("app27")
        if route:
            return widget
        grid = getattr(self.owner.desktop, "grid", None)
        if grid:
            grid.attach_drag(widget, app.app_id, "launcher", self)
            widget.set_tooltip_text(app.name + " · 拖到桌面或按 Ctrl+D 固定")
        # The row owns its controllers. Capturing the row in one of their
        # signal handlers would keep the old button and icon alive on reflow.
        def open_context(controller, *_):
            row = controller.get_widget()
            if row is None:
                return False
            self._row_menu(row, app, index)
            return True

        secondary = Gtk.GestureClick(button=3)
        secondary.connect("pressed", open_context)
        widget.add_controller(secondary)

        def row_key(_keys, code, _keycode, state):
            if code == Gdk.KEY_Menu or (code == Gdk.KEY_F10 and state & Gdk.ModifierType.SHIFT_MASK):
                return open_context(_keys)
            if code == Gdk.KEY_d and state & Gdk.ModifierType.CONTROL_MASK:
                return self._pin(app.app_id)
            return False

        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", row_key)
        widget.add_controller(keys)
        return widget

    def _render_docs(self):
        while self.docs.get_first_child():
            self.docs.remove(self.docs.get_first_child())
        query = self._query.strip().casefold()
        self.matches = [doc for doc in self.documents if query in doc[1].casefold()]
        self.recent.set_visible(not self.all_apps or bool(query))
        self.recent_link.set_visible(len(self.matches) > 4)
        set_link(self.recent_link, "收起" if self.all_recent else "查看全部", not self.all_recent)
        if not self.matches:
            self.docs.attach(text("未找到匹配的文件" if query else "暂无最近使用的文件", "muted",
                                  xalign=0), 0, 0, self.doc_columns, 1)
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
                             index % self.doc_columns, index // self.doc_columns, 1, 1)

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
        fade_in(self.panel, self.owner)
        self._override_redirect = True
        return True

    def _unpresent_window(self):
        self.preedit = self.confirming = False
        if self.window and self.window.get_mapped():
            focus_window(self.window, restore=True)
        return super()._unpresent_window()

    def stop(self):
        self._built = False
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
        panel.append(avatar(62))
        panel.append(text("电源与会话", "power-title"))
        hint = user_name() + "，重启或关机前，请先保存正在编辑的文件。"
        if os.path.isfile("/run/systemd/sleep.conf.d/30-ming-virtual-standby.conf"):
            hint = "请先保存文件。睡眠后可轻按虚拟机的电源键唤醒。"
        if getattr(status,"install_media",False):
            hint = "当前为试用环境，没有个人密码保护。安装过程中请勿关机。"
        reminder = text(hint, "power-hint", ellipsize=3)
        reminder.set_max_width_chars(42)
        self.reminder, self.default_hint = reminder, hint
        panel.append(reminder)
        actions = Gtk.Box(homogeneous=True)
        actions.add_css_class("power-actions")
        status._menu_box = actions
        for key, glyph, label in (
                ("lock", "lock-keyhole", "锁屏"), ("suspend", "moon", "睡眠"),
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
            widget.set_visible(key != "suspend")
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
        fade_in(self.window.get_child(), status.owner)
        self.cancel.grab_focus()
        if key:
            status._on_menu_clicked(key)

    def close(self):
        self.status._show_confirm(None)
        if self.window.get_mapped():
            focus_window(self.window, restore=True)
        self.window.set_visible(False)
