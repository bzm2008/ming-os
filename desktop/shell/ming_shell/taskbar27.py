"""Ming 27 X11 底栏。三种布局共享按钮、应用模型、状态和全屏策略。"""

from pathlib import Path
import shutil
import threading
import time

from gi.repository import Gdk, Gio, GLib, Gtk

from . import dock, dock_model as model, jade27, layout27, panel, tokens, topbar_model, x11, sounds27
from .desktop import ART, DesktopLayer, button, icon, map_surface, position
from . import catalog27, dock_updates27, install_shortcuts, launcher_model, shell_model, status_collect, status_model
from . import dock_hover27
from .dock_reveal27 import FullscreenInput, Reveal
from .dock_settings27 import sync_dnd, write_dnd, write_dock_options
from .menus27 import PowerPanel, column, fade_in, focus_window, link_button, text


# 仅选取实际安装的 .desktop；保留原应用身份以便匹配 WM_CLASS。
APPS = (
    ("files", ("ming-files",)),
    ("world", ("ming-browser", "firefox-esr", "firefox", "chromium")),
    ("store", ("ming-store",)),
    ("tea", ("ming-assistant", "ming-tea", "ming-agent", "ming-agent-chat")),
    ("note", ("papyrus-workbench", "ming-notes", "org.gnome.TextEditor", "mousepad", "gedit")),
    ("photo", ("ming-photos", "org.gnome.Loupe", "org.gnome.eog", "feh")),
    ("video", ("ming-recorder", "ming-video", "vlc", "mpv")),
    ("terminal", ("ming-terminal",)),
    ("settings", ("ming-settings", "ming-control-center")),
)

# 只允许这里列出的操作。录屏和截图共用铭录的工作台，绝不传入采集参数。
RECORDER = Path("/usr/local/lib/ming-os/ming-recorder/main.py")
QUICK_TILES = (
    ("network", "wifi", "网络", "正在读取"),
    ("bluetooth", "bluetooth", "蓝牙", "设备管理"),
    ("dnd", "moon", "勿扰模式", "正在读取"),
    ("display", "monitor", "显示", "屏幕设置"),
    ("volume", "headphones", "声音", "输出设备"),
    ("care", "leaf", "关怀模式", "辅助设置"),
    ("recorder", "app-video", "录屏与截图", "打开铭录"),
    ("clipboard", "app-note", "剪贴板历史", "Super + V"),
)


def quick_tiles(settings):
    config = settings.get("dock")
    chosen = config.get("quick_tiles") if isinstance(config, dict) else None
    names = [item[0] for item in QUICK_TILES]
    chosen = chosen if isinstance(chosen, list) else ()
    return list(dict.fromkeys(name for name in chosen if name in names)) or names[:6]


def night_mode(settings):
    appearance = settings.get("appearance")
    appearance = appearance if isinstance(appearance, dict) else {}
    theme = settings.get("appearance.theme", appearance.get("theme", "auto"))
    return theme == "dark" or (theme == "auto" and bool(settings.get(
        "appearance.dark", appearance.get("dark"))))


def separator():
    line = Gtk.Separator(orientation=Gtk.Orientation.VERTICAL)
    line.set_valign(Gtk.Align.CENTER)
    return line


def glass(window, gap):
    window.add_css_class("ming27")
    box = Gtk.Box(spacing=gap)
    box.set_halign(Gtk.Align.CENTER)
    box.set_valign(Gtk.Align.CENTER)
    outer = Gtk.Box()
    outer.add_css_class("glass")
    outer.set_halign(Gtk.Align.FILL)
    outer.set_valign(Gtk.Align.FILL)
    box.set_hexpand(True)
    outer.append(box)
    window.set_child(outer)
    return box


class Status(panel.TopBar):
    """复用原有采集器、时钟定时器、电源确认流程，状态槽移动到右下。"""

    def __init__(self, owner, settings):
        self.owner = owner
        self.install_media=False
        try:
            import pwd, os
            self.install_media = (pwd.getpwuid(os.getuid()).pw_name=="minglive"
                                  and "boot=live" in Path("/proc/cmdline").read_text().split()
                                  and Path("/run/live/medium/live/filesystem.squashfs").is_file())
        except (ImportError, KeyError, OSError):
            pass
        super().__init__(owner.application, settings=settings, tokens=owner.tokens)

    def _build_content(self):
        self.window.remove_css_class("ming-topbar")
        self.window.set_title("Ming 状态")
        self.row = glass(self.window, 0)
        self.signals = Gtk.Box(hexpand=True)
        self.row.set_halign(Gtk.Align.FILL)
        self.row.append(self.signals)
        self._build_network(self.signals)
        self._build_volume(self.signals)
        self._build_battery(self.signals)
        for image, glyph in ((self._network_image, "wifi"), (self._volume_image, "volume-2")):
            image.set_from_file(str(ART / (glyph + ".svg")))
            image.set_opacity(.45)
        for slot in (self._network_button, self._volume_button, self._battery_button):
            slot.set_hexpand(True)
        self._build_updates()
        self.divider = separator()
        self.row.append(self.divider)
        clocks = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER)
        self._clock_label = Gtk.Label()
        self._clock_label.add_css_class("clock")
        self._clock_label.set_max_width_chars(8)
        self._clock_label.set_ellipsize(3)
        self._date_label = Gtk.Label()
        self._date_label.add_css_class("date")
        clocks.append(self._clock_label)
        clocks.append(self._date_label)
        self.clock_button = button(clocks, "控制中心", self.open_center)
        self.row.append(self.clock_button)
        self.bell = button(icon("bell", 19), "通知", self.open_history)
        self.row.append(self.bell)
        self.center = self._popover_for(self.clock_button)
        self.history = self._popover_for(self.bell)
        self.clipboard_panel = None
        self._build_center()
        self.configure()
        self._refresh_clock()

    @staticmethod
    def _popover_for(anchor):
        popover = Gtk.Popover()
        popover.set_position(Gtk.PositionType.TOP)
        popover.set_has_arrow(False)
        popover.set_parent(anchor)
        return popover

    def _show_popover(self, popover):
        # GTK 默认贴着按钮顶边弹出。按钮在玻璃栏内居中，需再让出其上方的空隙。
        host = self.owner.window if self.owner.plan.joined else self.window
        ok, rect = popover.get_parent().compute_bounds(host)
        top = round(rect.get_y()) if ok else self.owner.plan.right[3] // 2
        shift = 0
        if ok:
            anchor = rect.get_x() + rect.get_width() / 2
            if self.owner.plan.joined:
                anchor -= self.owner.plan.right[0] - self.owner.plan.surface[0]
            natural = popover.get_child().measure(Gtk.Orientation.HORIZONTAL, -1)[1]
            padding = 42 if popover.has_css_class("control27") else 34
            shift = self.owner.plan.popup_offset(anchor, natural + padding)
        popover.set_offset(shift, -top - 12)
        popover.popup()
        fade_in(popover.get_child(), self.owner)

    def configure(self):
        plan = self.owner.plan
        badge = self.update_button.get_visible()
        margin = 4 if plan.minimal else 8
        self.row.set_margin_start(margin)
        self.row.set_margin_end(margin)
        self.clock_button.set_size_request(64 if plan.minimal else 74, plan.hit)
        self.bell.set_size_request(34, plan.hit)
        self._clock_label.set_max_width_chars(6 if plan.compact else 7)
        self._network_button.set_visible(not (plan.minimal and badge))
        self.update_icon.set_pixel_size(16 if plan.compact else 19)
        self.bell.set_visible(not plan.minimal)
        self.extras.set_visible(plan.minimal)
        anchor = self.clock_button if plan.minimal else self.bell
        if self.history.get_parent() is not anchor:
            self.history.unparent()
            self.history.set_parent(anchor)
        self.divider.set_visible(not plan.minimal)
        self._date_label.set_visible(not plan.compact and plan.text_scale<1.25)
        self._refresh_clock()
        self._volume_button.set_visible(not plan.minimal)
        self._battery_button.set_visible(not plan.minimal and
                                         bool(self._snapshot and self._snapshot.battery.visible))
        for image in (self._network_image, self._volume_image, self._battery_image):
            image.set_pixel_size(18 if plan.compact else 21)
            image.get_parent().set_halign(Gtk.Align.CENTER)

    def _build_updates(self):
        overlay = Gtk.Overlay()
        self.update_icon = icon("rotate-cw", 19)
        overlay.set_child(self.update_icon)
        self.update_count = dock.Dock._build_badge("1")
        overlay.add_overlay(self.update_count)
        overlay.set_size_request(29, 30)
        self.update_icon.set_halign(Gtk.Align.START)
        self.update_icon.set_valign(Gtk.Align.END)
        self.update_button = button(overlay, "更新中心", self.open_updates)
        self.update_button.set_visible(False)
        self.signals.append(self.update_button)
        self.updates = self._popover_for(self.update_button)
        self.updates.add_css_class("control27")
        self.summary = self._update_monitor = self._update_retry = None
        self._update_path = dock_updates27.cache_path()

    def watch_updates(self):
        # 调度者以 rename 写入文件。监视目录，文件替换后仍能继续收到通知。
        path = self._update_path
        try:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            folder = Gio.File.new_for_path(str(path.parent))
            self._update_monitor = folder.monitor_directory(Gio.FileMonitorFlags.WATCH_MOVES, None)
            self._update_monitor.connect("changed", self._updates_changed)
        except (OSError, GLib.Error):
            pass
        self.refresh_updates()
        # 覆盖“稍后”过期、目录被替换和监视不可用的情况，只读取本地缓存。
        self._update_retry = GLib.timeout_add_seconds(30, self._poll_updates)

    def _poll_updates(self):
        # 定时勿扰的开始和结束无需手动切换，更新中心也要感知。
        self._update_dnd()
        return self.refresh_updates()

    def _updates_changed(self, monitor, file, other, event):
        if any(f and f.get_basename() == self._update_path.name for f in (file, other)):
            self.refresh_updates()

    def refresh_updates(self):
        current = dock_updates27.read_summary(self._update_path)
        if current and current.snoozed_until > time.time():
            current = None
        if self.summary == current:
            return True
        self.summary = current
        if not current:
            self.updates.popdown()
        else:
            self.update_count.set_text(current.badge)
            self.update_button.set_tooltip_text(current.title)
            if self.updates.get_visible():
                self._update_content()
        self.update_button.set_visible(bool(current))
        self.configure()
        return True

    def _update_content(self):
        summary = self.summary
        content = column(10)
        content.set_size_request(min(300, self.owner.monitor[2] - 64), -1)
        content.append(text(summary.title, "heading", xalign=0))
        for line in summary.details:
            detail = text(line, "detail", xalign=0, wrap=True, wrap_mode=2)
            detail.set_max_width_chars(24)
            content.append(detail)
        self.update_error = text("无法打开更新中心", "detail", visible=False)
        content.append(self.update_error)
        actions = Gtk.Box(spacing=12, halign=Gtk.Align.END)
        for label, later in (("稍后提醒", True), ("打开更新中心", False)):
            action = Gtk.Button(label=label)
            if not later:
                action.add_css_class("tile")
                action.add_css_class("on")
            action.connect("clicked", self._update_action, later)
            actions.append(action)
        content.append(actions)
        self.updates.set_child(content)

    def open_updates(self):
        self.refresh_updates()
        if self.summary:
            self._update_content()
            self._show_popover(self.updates)

    def _update_action(self, widget, later):
        argv = [dock_updates27.UPDATE_CENTER] + (["--later"] if later else [])
        if dock.launch_argv(argv):
            self.updates.popdown()
        else:
            self.update_error.set_visible(True)

    def _build_center(self):
        self.center.add_css_class("control27")
        content = column(10)
        header = Gtk.Box(spacing=6)
        header.append(text("控制中心", "heading", xalign=0, hexpand=True))
        self.edit = Gtk.Button(label="编辑")
        self.edit.connect("clicked", self._edit_tiles)
        header.append(self.edit)
        if "settings" in self.owner.apps:
            header.append(button(icon("settings", 19), "全部设置", self._settings))
        self.power = PowerPanel(self)
        self.power_button = button(icon("power", 20), "电源与会话", self.open_power)
        self.power_button.add_css_class("bubble")
        header.append(self.power_button)
        content.append(header)

        # 超窄逻辑屏（例如小屏 200%）从控制中心保留被折叠的三项操作。
        self.extras = Gtk.Box(homogeneous=True)
        for label, callback in (
                ("全局搜索", getattr(self.owner.application, "open_search",
                                   self.owner.application.apply_show_launcher)),
                ("多任务", self.owner.toggle_overview), ("通知", self.open_history)):
            action = Gtk.Button(label=label)
            action.connect("clicked", self._open_extra, callback)
            self.extras.append(action)
        content.append(self.extras)

        self.tiles, self.tile_labels, self.tile_icons = {}, {}, {}
        self.tile_grid = Gtk.Grid(column_spacing=10, row_spacing=10, column_homogeneous=True)
        self.chosen = quick_tiles(self.settings)
        self.editor = column(10, visible=False)
        self._build_preferences()
        self.editor.append(text("快捷项", "section", xalign=0))
        self.options = column(2)
        self.options.add_css_class("tile-options")
        self.editor.append(self.options)
        self.choices = {}
        self.choice_rows = {}
        for name, glyph, title, hint in QUICK_TILES:
            option = Gtk.Box()
            choice = Gtk.CheckButton(label=title, hexpand=True)
            option.append(choice)
            up = button(icon("chevron-up", 17), "上移" + title, lambda n=name: self._raise_tile(n))
            option.append(up)
            self.choices[name] = choice
            self.choice_rows[name] = option
            labels = column(1, hexpand=True)
            labels.append(text(title, xalign=0, ellipsize=3))
            detail = text(hint, "detail", xalign=0, ellipsize=3)
            self.tile_labels[name] = detail
            labels.append(detail)
            row = Gtk.Box(spacing=9, valign=Gtk.Align.CENTER)
            image = icon(glyph, 20)
            self.tile_icons[name] = (image, glyph)
            row.append(image)
            row.append(labels)
            widget = Gtk.Button(child=row)
            widget.set_tooltip_text(title)
            widget.add_css_class("tile")
            widget.connect("clicked", self._tile_clicked, name)
            self.tiles[name] = widget
            if (name == "recorder" and not RECORDER.is_file()) or (
                    name not in ("dnd", "clipboard", "recorder")
                    and not self._tool(name) and "settings" not in self.owner.apps):
                widget.set_sensitive(False)
                detail.set_text("未安装")
        self._layout_tiles()
        middle = column()
        middle.append(self.tile_grid)
        middle.append(self.editor)
        self.tile_scroll = Gtk.ScrolledWindow(propagate_natural_height=True)
        self.tile_scroll.set_policy(Gtk.PolicyType.EXTERNAL, Gtk.PolicyType.AUTOMATIC)
        self.tile_scroll.set_child(middle)
        content.append(self.tile_scroll)
        from .tray27_gtk import Tray
        self.tray = Tray(self.owner.application.get_dbus_connection(), self._tray_allowed,
                         self.center.popdown)
        content.append(self.tray.group)
        self.center.connect("closed", self._center_closed)

        self.sliders, self.devices, self.readings = {}, {}, {}
        self.pending, self.targets, self.probes = {}, {}, {}
        self.writing = set()
        self.stopped = False
        self._menu_check = None
        for name, glyph, label in (("brightness", "sun", "亮度"), ("volume", "volume-2", "音量")):
            row = Gtk.Box(spacing=6)
            row.add_css_class("meter")
            if name == "volume":
                self.mute = button(icon(glyph, 20), "静音或恢复声音", self._toggle_mute)
                self.mute.set_sensitive(False)
                row.append(self.mute)
            else:
                symbol = icon(glyph, 20)
                symbol.set_margin_start(8)
                symbol.set_margin_end(8)
                row.append(symbol)
            scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
            scale.set_hexpand(True)
            scale.set_draw_value(False)
            scale.set_tooltip_text(label)
            scale.set_sensitive(False)
            row.append(scale)
            reading = Gtk.Box(spacing=4)
            value = text("不可用", "value", xalign=1)
            reading.append(value)
            reading.append(icon("chevron-right", 15))
            device = button(reading, "选择" + label + "设备", lambda n=name: self._open_device(n))
            device.set_sensitive("settings" in self.owner.apps or bool(self._tool(name)))
            self.devices[name] = device
            row.append(device)
            handler = scale.connect("value-changed", self._queue_change, name)
            self.sliders[name] = (scale, value, handler)
            content.append(row)
        self.control_message = text("", "detail", visible=False, wrap=True, wrap_mode=2)
        self.control_message.set_lines(2)
        self.control_message.set_ellipsize(3)
        content.append(self.control_message)
        bottom = Gtk.Box(spacing=7)
        self.battery_line = Gtk.Box(spacing=8, hexpand=True, visible=False)
        self.battery_line.append(icon("battery-full", 20))
        self.remaining = text("", ellipsize=3)
        self.battery_line.append(self.remaining)
        bottom.append(self.battery_line)
        if "settings" in self.owner.apps:
            settings = link_button("全部设置", self._settings)
            settings.set_halign(Gtk.Align.END)
            settings.set_hexpand(True)
            bottom.append(settings)
        content.append(bottom)
        self.center_scroll = Gtk.ScrolledWindow(propagate_natural_height=True)
        self.center_scroll.set_policy(Gtk.PolicyType.EXTERNAL, Gtk.PolicyType.AUTOMATIC)
        self.center_scroll.set_child(content)
        self.center.set_child(self.center_scroll)

    def _tray_allowed(self):
        state = getattr(self.owner.application, "shell_state", None)
        return not self.stopped and self.center.get_mapped() and getattr(state, "locked", None) is False

    def _center_closed(self, *_):
        self.tray.group.set_expanded(False)
        self._set_editing(False)

    def _build_preferences(self):
        row = Gtk.Box(spacing=8)
        row.append(text("任务栏大小", "section", xalign=0, hexpand=True))
        self.size_mode = Gtk.DropDown.new_from_strings(["自动", "紧凑", "标准", "大号", "自定义"])
        row.append(self.size_mode)
        self.editor.append(row)

        def slider(label, low, high, suffix):
            row = Gtk.Box(spacing=8)
            row.append(text(label))
            scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, low, high, 1)
            scale.set_draw_value(False)
            scale.set_hexpand(True)
            scale.set_tooltip_text(label)
            row.append(scale)
            value = text("", "value", xalign=1)
            row.append(value)
            scale.connect("value-changed", lambda s: value.set_text(str(round(s.get_value())) + suffix))
            value.set_text(str(low) + suffix)
            self.editor.append(row)
            return scale

        self.size = slider("图标大小", 32, 96, " px")
        self.opacity = slider("不透明度", 35, 100, "%")
        self.size_mode.connect("notify::selected", self._size_changed)
        self.edge = Gtk.CheckButton(label="全屏时从底边唤出任务栏")
        self.edge.set_tooltip_text("关闭后仍可按 Super + H 临时显示任务栏")
        self.editor.append(self.edge)

    def _open_extra(self, _button, callback):
        self.center.popdown()
        callback()

    def _size_changed(self, *_):
        self.size.get_parent().set_visible(
            self.size_mode.get_selected() == layout27.SIZE_MODES.index("custom"))

    def _layout_tiles(self):
        grid = self.tile_grid
        while grid.get_first_child():
            grid.remove(grid.get_first_child())
        cols = 1 if self.owner.plan.center_width < 325 else 2
        for index, name in enumerate(self.chosen):
            grid.attach(self.tiles[name], index % cols, index // cols, 1, 1)

    def _raise_tile(self, name):
        index = self.tile_order.index(name)
        if index:
            self.tile_order.insert(index - 1, self.tile_order.pop(index))
            previous = self.choice_rows[self.tile_order[index - 2]] if index > 1 else None
            self.options.reorder_child_after(self.choice_rows[name], previous)

    def _set_editing(self, editing):
        self.edit.set_label("完成" if editing else "编辑")
        self.editor.set_visible(editing)
        self.tile_grid.set_visible(not editing)
        self.tile_scroll.get_vadjustment().set_value(0)

    def _edit_tiles(self, _button):
        self.control_message.set_visible(False)
        if not self.editor.get_visible():
            self.tile_order = self.chosen + [name for name in self.choices if name not in self.chosen]
            while self.options.get_first_child():
                self.options.remove(self.options.get_first_child())
            for name in self.tile_order:
                self.choices[name].set_active(name in self.chosen)
                self.options.append(self.choice_rows[name])
            prefs = self.owner.preferences
            self.size_mode.set_selected(layout27.SIZE_MODES.index(prefs["size_mode"]))
            self.size.set_value(prefs["icon_size"])
            self.opacity.set_value(prefs["opacity"])
            self._size_changed()
            self.edge.set_active(self.owner.reveal.edge_enabled)
            self._set_editing(True)
            return
        chosen = [name for name in self.tile_order if self.choices[name].get_active()]
        if not chosen:
            self._message("请至少选择一个快捷项。")
            return
        options = dict(size_mode=layout27.SIZE_MODES[self.size_mode.get_selected()],
                       icon_size=round(self.size.get_value()), opacity=round(self.opacity.get_value()),
                       quick_tiles=chosen, fullscreen_edge=self.edge.get_active())
        try:
            write_dock_options(options)
        except (OSError, ValueError, RecursionError):
            self._message("无法保存，请检查设置文件后再试。")
            return
        self._set_editing(False)
        old = self.settings.get("dock")
        self.owner.apply_preferences({**self.settings, "dock": {
            **(old if isinstance(old, dict) else {}), **options}})
        self.edit.grab_focus()

    def _message(self, message):
        self.control_message.set_text(message)
        self.control_message.set_tooltip_text(message or None)
        self.control_message.set_visible(bool(message))

    def _open_device(self, name):
        settings = self.owner.apps.get("settings")
        argv = settings.exec_argv + ["--page", "levels"] if settings else [self._tool(name)]
        if argv[0] and dock.launch_argv(argv):
            self.center.popdown()
        else:
            self._message("无法打开设备设置。")

    def _set_reading(self, name, number, minimum=0):
        if name in self.writing or name in self.pending:
            return
        scale, value, handler = self.sliders[name]
        scale.set_sensitive(number is not None)
        scale.handler_block(handler)
        try:
            scale.set_range(minimum, 100)
            scale.set_value(number or 0)
        finally:
            scale.handler_unblock(handler)
        value.set_text("%d%%" % number if number is not None else "不可用")

    def _apply_reading(self, name, result):
        if self.stopped or name in self.pending or name in self.writing:
            return
        # 已提交的按键读回优先于开面板时仍在途的旧探测。
        self.probes.pop(name, None)
        self.readings[name] = result
        number = result.get("level")
        if not result.get("target"):
            number = None
        self._set_reading(name, number, result.get("minimum", 0))
        label = "亮度" if name == "brightness" else "音量"
        target = result.get("reason") or result.get("label") or "设备不可用"
        details = result.get("description")
        if details and details != target and not result.get("reason"):
            target += "\n" + details
        self.devices[name].set_tooltip_text("选择%s设备 · %s" % (label, target))
        muted = name == "volume" and number is not None and result.get("muted")
        if muted:
            self.sliders[name][1].set_text("已静音")
        caption = "静音前音量 %d%%" % number if muted else label
        self.sliders[name][0].set_tooltip_text(caption + " · " + target)
        if name == "volume":
            self.mute.set_sensitive(number is not None)
            self.mute.set_tooltip_text("恢复声音" if result.get("muted") else "静音")
            self.mute.get_child().set_opacity(.48 if result.get("muted") else 1)
            if self.tiles["volume"].get_sensitive():
                self.tile_labels["volume"].set_text(result.get("label") or "输出设备")
                self.tiles["volume"].set_tooltip_text("声音 · " + target)

    def _probe(self, name):
        if name in self.probes or name in self.pending or name in self.writing or self.stopped:
            return
        request = self.probes[name] = object()

        def receive(result):
            if self.probes.get(name) is request:
                self.probes.pop(name)
                self._apply_reading(name, result)
            return False

        def read():
            try:
                result = status_collect.read_control(name, runner=self.collector.runner)
            except (OSError, ValueError, TypeError):
                result = {"ok": False, "reason": "无法读取设备"}
            GLib.idle_add(receive, result)

        threading.Thread(target=read, daemon=True).start()

    def _queue_change(self, scale, name):
        target = self.readings.get(name, {}).get("target")
        if not target or self.stopped:
            return
        # 同一轮拖动只锁定一次。中途切换耳机或背光时拒绝向新设备套用旧值。
        self.targets.setdefault(name, target)
        self.probes.pop(name, None)
        self.sliders[name][1].set_text("%d%%" % round(scale.get_value()))
        if name in self.pending:
            GLib.source_remove(self.pending[name])
        self.pending[name] = GLib.timeout_add(90, self._commit, name)

    def _toggle_mute(self):
        if "volume" in self.pending or "volume" in self.writing or self.stopped:
            return
        target = self.readings.get("volume", {}).get("target")
        if target:
            self.targets["volume"] = target
            self.probes.pop("volume", None)
            self._commit("volume", toggle=True)

    def _commit(self, name, toggle=False):
        if name in self.writing:
            return True
        self.pending.pop(name, None)
        self.writing.add(name)
        number = None if toggle else round(self.sliders[name][0].get_value())
        target = self.targets[name]

        def write():
            try:
                result = status_collect.write_control(name, number, runner=self.collector.runner,
                                                      expected=target, toggle=toggle)
            except (OSError, ValueError, TypeError):
                result = {"ok": False, "reason": "调节失败，请检查设备和权限。"}
            GLib.idle_add(self._readback, name, result)

        threading.Thread(target=write, daemon=True).start()
        return False

    def _readback(self, name, result):
        self.writing.discard(name)
        if self.stopped or name in self.pending:
            return False
        self.targets.pop(name, None)
        self._apply_reading(name, result)
        self._message("" if result.get("ok") else result.get("reason") or "调节失败，请检查设备。")
        if name == "volume" and sounds27.cue_for_volume(result):
            sounds27.play_async("volume")
        elif not result.get("ok"):
            sounds27.play_async("warning")
        return False

    def stop_controls(self):
        self.stopped = True
        self.tray.close()
        self._menu_check = None
        if self.clipboard_panel:
            self.clipboard_panel.stop()
        for source in self.pending.values():
            GLib.source_remove(source)
        self.pending.clear()
        if self._update_monitor:
            self._update_monitor.cancel()
        if self._update_retry:
            GLib.source_remove(self._update_retry)
        self.center.unparent()
        self.history.unparent()
        self.updates.unparent()
        self.close_power()
        self.power.window.destroy()

    def refresh_status(self, battery=False, session=False):
        result = super().refresh_status(battery=battery, session=session)
        # NativeSessionClient 对锁屏、注销和连接中断均返回不可达。
        if session and self.clipboard_panel and not self.collector.session_state().get("reachable"):
            self.clipboard_panel.reset()
        return result

    def apply_menu(self, items):
        result = super().apply_menu(items)
        sleep = status_model.menu_item(items, "suspend")
        self._menu_buttons["lock"].set_visible(not self.install_media)
        self._menu_buttons["suspend"].set_visible(not self.install_media and bool(sleep and sleep.enabled))
        if self._pending_item:
            current = status_model.menu_item(items, self._pending_item.key)
            if not current or not current.enabled:
                self._show_confirm(None)
                self.show_reason(current.reason if current else "该操作已不可用")
        return result

    def dispatch_menu(self, key):
        current = status_model.menu_item(self._snapshot.menu if self._snapshot else (), key)
        if not current or not current.enabled:
            self.show_reason(current.reason if current else "会话服务不可用")
            return False
        if self.clipboard_panel:
            self.clipboard_panel.reset()
        if super().dispatch_menu(key):
            self.close_power()
            return True
        return False

    def start_status(self):
        result = super().start_status()
        # Session startup may still be in progress when the shell first maps.
        # Fetch capabilities sooner than the ten-second background poll.
        self._refresh_power_options(6)
        return result

    def _refresh_power_options(self, remaining):
        if self.stopped or self._power_busy or not isinstance(
                self.collector.session, status_collect.NativeSessionClient):
            return False
        baseline = self.collector.session_state()
        if baseline.get("reachable"):
            return False
        if self._menu_check is not None:
            return True
        request = self._menu_check = object()

        def receive(reply):
            if self._menu_check is not request:
                return False
            self._menu_check = None
            if self.stopped or self._power_busy:
                return False
            menu = self.collector.accept_ready_session(baseline, reply)
            if menu is not None and self._snapshot:
                old = self._snapshot
                self._snapshot = status_model.StatusSnapshot(old.network, old.volume, old.battery, menu)
                self.apply_menu(menu)
            elif not self.collector.session_state().get("reachable"):
                if remaining:
                    GLib.timeout_add(450, retry)
                elif self.power.window.get_visible() and self._snapshot:
                    self.apply_menu(self._snapshot.menu)
            return False

        def retry():
            self._refresh_power_options(remaining-1)
            return False

        def probe():
            try:
                reply = self.collector.session.probe()
            except Exception:
                reply = None
            GLib.idle_add(receive, reply)

        try:
            threading.Thread(target=probe, daemon=True).start()
        except RuntimeError:
            self._menu_check = None
            return False
        return True

    def open_power(self, key=None):
        # A direct advanced request just after unlock must not depend on
        # a ten-second-old "session locked" snapshot. Only present the
        # ordinary confirmation. A refresh never dispatches the action.
        if key == "logout" and not self._power_busy and not self.stopped:
            self.refresh_status(session=True)
        if self.clipboard_panel:
            self.clipboard_panel.close()
        unavailable = self.install_media and key in ("lock","suspend","hibernate")
        self.power.show(None if unavailable else key)
        if unavailable:
            self.show_reason("试用环境没有个人密码。请完成安装后使用锁屏和睡眠。")
        elif self._refresh_power_options(5):
            self.show_reason("正在检查可用的电源选项…")

    def _show_confirm(self, item):
        super()._show_confirm(item)
        if getattr(self, "power", None):
            self.power.reminder.set_text(
                "注销将关闭此账户的应用，请先保存正在编辑的文件。"
                if item and item.key == "logout" else self.power.default_hint)
        if item and self._confirm_ok_button:
            self._confirm_ok_button.set_label("确认" + item.label)

    def _set_power_busy(self, busy):
        super()._set_power_busy(busy)
        # 确认后关闭面板不能撤回已经提交的请求。
        self.power.cancel.set_label("关闭面板" if busy else "取消")

    def _power_finished(self, key, ok, detail):
        super()._power_finished(key, ok, detail)
        if ok and not self.stopped:
            self.close_power()
        return False

    def close_power(self):
        self.power.close()

    def open_menu(self):
        self.open_power()
        return True

    def _settings(self):
        self.center.popdown()
        self.owner.open_app("settings")

    @staticmethod
    def _tool(name):
        program = {"bluetooth": "blueman-manager", "volume": "pavucontrol"}.get(name)
        return shutil.which(program) if program else None

    def _tile_clicked(self, widget, name):
        if name == "clipboard":
            self.toggle_clipboard()
            return
        if name == "recorder":
            if RECORDER.is_file() and dock.launch_argv(["/usr/bin/python3", str(RECORDER)]):
                self.center.popdown()
            else:
                self.control_message.set_text("无法打开铭录，请检查是否已安装。")
                self.control_message.set_visible(True)
            return
        if name == "dnd":
            service = self.owner.application.notifications
            if service:
                service.model.set_dnd(not service.model.dnd)
                self._update_dnd()
                try:
                    write_dnd(service.model.dnd)
                except (OSError, ValueError, RecursionError):
                    self.control_message.set_text("无法保存勿扰设置，本次会话仍然生效。")
                    self.control_message.set_visible(True)
            return
        tool = self._tool(name)
        page = {"network": "network", "bluetooth": "network", "display": "display",
                "volume": "levels", "care": "care"}[name]
        settings = self.owner.apps.get("settings")
        argv = [tool] if tool else []
        if not tool and settings:
            argv = settings.exec_argv + ["--page", page]
        if argv and dock.launch_argv(argv):
            self.center.popdown()
        else:
            self.control_message.set_text("无法打开设置，请检查是否已安装。")
            self.control_message.set_visible(True)

    def _mark_tile(self, name, active):
        tile = self.tiles[name]
        (tile.add_css_class if active else tile.remove_css_class)("on")
        image, glyph = self.tile_icons[name]
        path = ART / (glyph + ("-light" if active else "") + ".svg")
        # This is a bundled glyph and only two variants exist. Frequent
        # status polls must not parse it again while its state is unchanged.
        if getattr(image, "_ming_tile_source", None) != path or image.get_paintable() is None:
            image.set_from_file(str(path))
            image._ming_tile_source = path

    def _update_dnd(self):
        service = self.owner.application.notifications
        self.tiles["dnd"].set_sensitive(bool(service))
        on = sync_dnd(service)
        label = "已开启" if on else "已关闭" if service else "不可用"
        if on and not service.model.dnd:
            label = "定时开启"
        self.tile_labels["dnd"].set_text(label)
        self._mark_tile("dnd", on)

    def toggle_clipboard(self):
        if self.owner.application.shell_state.locked:
            if self.clipboard_panel:
                self.clipboard_panel.reset()
            return
        if self.clipboard_panel is None:
            from .clipboard_gtk27 import ClipboardPanel
            self.clipboard_panel = ClipboardPanel(self)
        self.clipboard_panel.toggle()

    def open_center(self):
        plan = self.owner.plan
        available = self.owner.monitor[3] - plan.panel_bottom - 64
        self.center_scroll.set_size_request(plan.center_width - 42, -1)
        self.center_scroll.set_max_content_height(max(104, available))
        # 标题、音量、亮度与底部操作固定，编辑项和过长的快捷列表独立滚动。
        self.tile_scroll.set_max_content_height(max(56, available - 220))
        self._update_dnd()
        self._message("")
        self._show_popover(self.center)
        for name in self.sliders:
            self._probe(name)

    def open_history(self):
        service = self.owner.application.notifications
        notifications = service.model.history if service else []
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.append(Gtk.Label(label="通知" if notifications else "暂无通知"))
        for item in reversed(notifications[-6:]):
            line = Gtk.Label(label="%s　%s" % (item.app_name, item.summary), xalign=0)
            line.set_max_width_chars(32)
            line.set_single_line_mode(True)
            line.set_ellipsize(3)
            box.append(line)
        self.history.set_child(box)
        self._show_popover(self.history)

    def _on_status_clicked(self, _button):
        self.open_center()

    def _apply_view(self, widget, image, label, view):
        result = super()._apply_view(widget, image, None, view)
        if image is not None:
            image.set_opacity(1)
        if view.slot == "network":
            self.tile_labels["network"].set_text(view.text)
            self._mark_tile("network", view.icon == "net-wired" or view.icon.startswith("net-wireless"))
        elif view.slot == "battery":
            self.battery_line.set_visible(view.visible)
            self.remaining.set_text("剩余 " + view.text)
        elif view.slot == "volume":
            number = 0 if view.icon == "vol-muted" else None
            if view.text.endswith("%") and view.text[:-1].isdigit():
                number = int(view.text[:-1])
            if self.center.get_visible():
                current = self.readings.get("volume", {})
                if current.get("level") != number or bool(current.get("muted")) != (view.icon == "vol-muted"):
                    self._probe("volume")
        self.configure()
        return result

    def _refresh_clock(self):
        now = time.localtime()
        text, date = topbar_model.clock_text(now, self.settings)
        marker = topbar_model.ampm_marker(now, self.settings)
        self._last_text = text
        self._clock_label.set_text((text + " " + marker).strip())
        self._date_label.set_text("%d月%d日" % (now.tm_mon, now.tm_mday) if date else "")
        if date and not self._date_label.get_visible():
            self.clock_button.set_tooltip_text("%d月%d日 · 控制中心" % (now.tm_mon, now.tm_mday))
        else:
            self.clock_button.set_tooltip_text("控制中心")
        if self.owner.desktop:
            self.owner.desktop.tick(now)
        return True

    def _fit_to_screen(self):
        return self.owner.plan.right

    def _setup_autohide(self):
        return False

    def _apply_transparency(self):
        return False

    def _apply_tokens(self):
        return True

    def _apply_strut(self):
        return True

    def present(self):
        # 统一交由 Taskbar 管理，以免再次激活 shell 时强行盖住全屏应用。
        return True


class Taskbar(dock.Dock):
    def __init__(self, app, theme, settings):
        self._anchor_tick = None
        self._icon_rects = {}
        self.monitor = dock.monitor_geometry()
        self.preview = None
        self.preferences = self._preferences(settings.get("dock"))
        self._appearance = jade27.appearance(settings)
        self._hover_profile = dock_hover27.profile(settings)
        self._magnifier = dock_hover27.Hover("off")
        self._text_settings = None
        self._text_listener = None
        self._text_pending = None
        source = Gio.SettingsSchemaSource.get_default()
        schema = source.lookup("org.gnome.desktop.interface", True) if source else None
        if schema and schema.has_key("text-scaling-factor"):
            self._text_settings = Gio.Settings.new_full(schema, None, None)
        self.text_factor = self._read_text_factor()
        self.plan = layout27.layout(self.monitor, 1, self.preferences, self.text_factor)
        self.night = night_mode(settings)
        self.reduced = shell_model.desktop_effects(settings)[1]
        self.desktop = None
        self._timer = None
        self._busy = {}
        self.overview = None
        self.catalog_watch = catalog27.Watch(self._catalog_update)
        entries = dock.read_desktop_entries()
        self.art = {}
        self._index_apps(entries)
        config = settings.get("dock")
        config = config if isinstance(config, dict) else {}
        self.reveal = Reveal(edge_enabled=config.get("fullscreen_edge") is not False)
        self._fullscreen_input = self._hover_timer = None
        pinned = config.get("pinned")
        if not isinstance(pinned, list):
            pinned = [(entry.app_id, entry.desktop_file) for entry in self.apps.values()]
        pinned = [pair for pair in model.normalize_pinned(pinned)
                  if pair[0] not in model.UNREMOVABLE_APP_IDS]
        super().__init__(app, tokens=theme, pinned=pinned, settings=config)
        self._entries = entries
        self._entries_loaded = True
        self.left = Gtk.Window(title="Ming 开始")
        self.left_box = glass(self.left, 0)
        self._build_left()
        self.status = Status(self, settings)
        self._windows = (self.left, self.window, self.status.window)
        self._slots = None
        self._arrange()
        from .dock_preview27 import Preview
        self.preview = Preview(app.get_dbus_connection(), self._preview_changed)
        self.status.watch_updates()
        if self._text_settings is not None:
            self._text_listener = self._text_settings.connect(
                "changed::text-scaling-factor", self._queue_text_refresh)
        for surface in self._windows:
            keys = Gtk.EventControllerKey()
            keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
            keys.connect("key-pressed", self._overlay_key)
            surface.add_controller(keys)

    @property
    def surfaces(self):
        return (self.window,) if self.plan.joined else self._windows

    def _arrange(self):
        """Reparent the three rows, never a duplicate task model or status collector."""
        frame = self.window.get_child()
        for mode in ("classic", "unified"):
            if mode == self.plan.mode:
                frame.add_css_class(mode)
            else:
                frame.remove_css_class(mode)
        rows = (self.left_box, self.box, self.status.row)
        if self.plan.joined and self._slots is None:
            self.left.set_visible(False)
            self.status.window.set_visible(False)
            self._slots = []
            for row in rows:
                row.get_parent().remove(row)
                slot = Gtk.Box()
                slot.append(row)
                frame.append(slot)
                self._slots.append(slot)
            # Only classic stretches the gap after the running applications.
            self._space = Gtk.Box(hexpand=True)
            frame.insert_child_after(self._space, self._slots[1])
        elif not self.plan.joined and self._slots is not None:
            for window, slot, row in zip(self._windows, self._slots, rows):
                slot.remove(row)
                frame.remove(slot)
                window.get_child().append(row)
            frame.remove(self._space)
            self._slots = self._space = None
        if self._slots:
            self._space.set_visible(self.plan.mode == "classic")
            widths = (self.plan.left[2] - 1, self.plan.middle[2], self.plan.right[2] - 1)
            for slot, width in zip(self._slots, widths):
                # One pixel at each end belongs to the frame border.
                slot.set_hexpand(False)
                slot.set_size_request(width, -1)

    def _preferences(self, config):
        value = self.preview.value if self.preview else None
        return dict(layout27.preferences(config), layout=value or layout27.layout_name(config))

    def _preview_changed(self, value):
        if not value:
            # An atomic save can finish before the directory monitor fires.
            from .oobe_launch import read_settings
            self.apply_preferences(read_settings())
        elif value != self.preferences["layout"]:
            self.preferences = dict(self.preferences, layout=value)
            self._reflow()

    def _read_text_factor(self):
        try:
            if self._text_settings is not None:
                return layout27.text_factor(self._text_settings.get_double("text-scaling-factor"))
        except (TypeError, ValueError, GLib.Error):
            pass
        return 1.0

    def _queue_text_refresh(self, *_):
        if not self._text_pending:
            self._text_pending = GLib.idle_add(self._reload_text)

    def _reload_text(self):
        self._text_pending = None
        requested = self._read_text_factor()
        if self.text_factor != requested:
            self.text_factor = requested
            self._reflow()
        return False

    def _apply_tokens(self):
        css = layout27.text_styles((ART / "shell.css").read_text(), self.text_factor)
        css += "\n.ming27 .glass { border-radius: %dpx; }" % min(34, self.plan.left[3] // 2)
        if self.night:
            css += (ART / "night.css").read_text()
        if self.reduced:
            css += "\n.ming27 button, .ming27 .glass button image { transition: none; }"
        self.glass_mode = jade27.resolve(self._appearance, self.reduced)
        css += jade27.shell_css(self.night, self.preferences["opacity"], self.reduced,
                                self._appearance, mode=self.glass_mode)
        css += "\n.ming27 .glass.classic { border-radius: 0; }"
        self._magnifier.configure(self.plan, self._hover_profile)
        css += dock_hover27.stylesheet(self.plan, self._hover_profile)
        return tokens.attach_window_css(
            "ming27", Gtk, Gdk, Gtk.CssProvider(), css,
            priority=Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)[0]

    def apply_preferences(self, settings):
        config = settings.get("dock")
        config = config if isinstance(config, dict) else {}
        prefs = self._preferences(config)
        night = night_mode(settings)
        reduced = shell_model.desktop_effects(settings)[1]
        self.status.settings = settings
        if self.desktop:
            self.desktop.apply_wallpaper(settings)
        self.reveal.edge_enabled = config.get("fullscreen_edge") is not False
        chosen = quick_tiles(settings)
        if chosen != self.status.chosen:
            self.status.chosen = chosen
            self.status._layout_tiles()
        appearance = jade27.appearance(settings)
        hover = dock_hover27.profile(settings)
        if (prefs, night, reduced, appearance, hover) == (
                self.preferences, self.night, self.reduced, self._appearance, self._hover_profile):
            return
        self._hover_profile = hover
        self._appearance = appearance
        old = self.preferences
        self.preferences, self.night, self.reduced = prefs, night, reduced
        if any(prefs[key] != old[key] for key in ("size_mode", "icon_size", "layout")):
            self._reflow()
        else:
            self._apply_tokens()

    def _reflow(self):
        self._painted_items = None
        for popover in self._popovers():
            popover.popdown()
        if self.status.clipboard_panel:
            self.status.clipboard_panel.close()
        self.refresh()
        self._apply_tokens()
        self._build_left()
        self.status.configure()
        self.status._layout_tiles()
        if self.desktop:
            self.desktop.resize(self.monitor, self.plan.reserve)
        launcher = getattr(self.application, "launcher", None)
        if launcher and launcher.visible:
            launcher.refit()
        if self.window.get_visible():
            self._place_all()

    def _build_left(self):
        row = self.left_box
        while row.get_first_child():
            row.remove(row.get_first_child())
        row.set_spacing(2 if self.plan.compact else 4)
        app = self.application

        def add(glyph, size, title, run):
            item = button(icon(glyph, size), title, run)
            item.set_size_request(self.plan.hit, self.plan.hit)
            row.append(item)

        add("app-mark", min(42, self.plan.icon), "应用菜单", app.apply_toggle_launcher)
        row.get_first_child().add_css_class("start-button")
        if not self.plan.minimal:
            row.append(separator())
            search = getattr(app, "open_search", app.apply_show_launcher)
            add("search", 21, "全局搜索", search)
            add("panels-top-left", 21, "多任务切换", self.toggle_overview)

    def toggle_overview(self):
        if self.status.clipboard_panel:
            self.status.clipboard_panel.close()
        if self.overview is None:
            from .tasks27 import Overview
            self.overview = Overview(self)
        self.overview.toggle()

    def _build_content(self):
        self.window.remove_css_class("ming-dock")
        self.box = glass(self.window, 0)
        self._magnifier.attach(self.box)
        from gi.repository import GObject
        target = Gtk.DropTarget.new(GObject.TYPE_STRING, Gdk.DragAction.COPY)
        target.connect("accept", lambda *_: bool(getattr(self.desktop, "grid", None)
                                                 and self.desktop.grid.drag))
        target.connect("drop", self._drop_app)
        self.window.add_controller(target)

    def _index_apps(self, entries):
        self._painted_items = None
        installed = {item.app_id: item for item in entries
                     if item.exec_argv and not item.hidden and item.type == "Application"}
        self.apps = {}
        self.art.clear()
        self.art[model.TRASH_KEY] = "app-bin"
        for name, stems in APPS:
            for stem in stems:
                item = installed.get(dock.derive_app_id(stem))
                if item:
                    self.apps[name] = item
                    if name == "tea":
                        self.art[item.app_id] = "tea"
                    elif stem == stems[0]:
                        self.art[item.app_id] = "app-" + name
                    break

    def _catalog_update(self, entries):
        if entries is None:
            return
        self._entries = entries
        self._entries_loaded = True
        self._index_apps(entries)
        self.refresh()
        grid = getattr(self.desktop, "grid", None)
        if grid:
            grid.update_catalog(entries, redraw=True)
        menu = getattr(self.application, "launcher", None)
        if menu and hasattr(menu, "replace_catalog"):
            menu.replace_catalog(entries)

    def _drop_app(self, target, value, x, y):
        """开始菜单或桌面可以把应用拖到中间栏，外部文本和整个文件夹均拒绝。"""
        if target is not None and self.plan.joined:
            start = self.plan.middle[0] - self.plan.surface[0]
            if not start <= x < self.plan.right[0] - self.plan.surface[0]:
                return False
        grid = getattr(self.desktop, "grid", None)
        if not grid or not grid.drag or grid.drag[2] != value:
            return False
        key, origin, _ = grid.drag
        tile = grid.layout.containing(key)
        if origin == "desktop" and tile and tile.folder:
            return False
        if key in model.UNREMOVABLE_APP_IDS or key in dict(self._pinned):
            return False
        entries = self._entries if hasattr(self, "_entries") else dock.read_desktop_entries()
        entry = next((item for item in entries if item.app_id == key and item.exec_argv
                      and not item.hidden and item.type == "Application"), None)
        if not entry:
            return False
        self._entries = entries
        self._pinned = model.pin_item(self._pinned, entry)
        for widget, item in zip(self._buttons, self._items):
            ok, rect = widget.compute_bounds(self.window)
            if ok and item.pinned and x < rect.get_x() + rect.get_width() / 2:
                self._pinned = model.reorder_pinned(self._pinned, key, item.app_id)
                break
        self._persist_pinned()
        self.refresh()
        return True

    def geometry(self):
        return self.plan.surface

    def icon_size(self):
        return self.plan.icon

    def _render(self, items):
        previous = self.plan
        self.plan = layout27.layout(self.monitor, len(items), self.preferences, self.text_factor)
        if self.plan != previous:
            self._arrange()
        self._items = layout27.fold(items, self.plan.capacity)
        style = (self.settings.get("show_separator"), self.settings.get("indicator_style"))
        if (self.plan == previous and self._painted_items is not None
                and self._painted_style == style and len(self._buttons) == len(self._items)
                and model.sync_dock_focus(self._painted_items, self._items)):
            # Keep GTK allocation, keyboard focus, popover anchors and icon
            # paintables across _NET_ACTIVE_WINDOW notifications.
            self._items = self._painted_items
            for widget, item in zip(self._buttons, self._items):
                if widget.has_css_class("ming-dock-item-active") != item.active:
                    change = widget.add_css_class if item.active else widget.remove_css_class
                    change("ming-dock-item-active")
            return
        self._painted_items = None
        overflow = getattr(self, "_overflow_popover", None)
        if overflow:
            overflow.unparent()
            self._overflow_popover = None
        for btn in self._buttons:
            popover = getattr(btn, "_dock_popover", None)
            if popover:
                popover.unparent()
        self._magnifier.clear()
        self._clear_box()
        self._buttons = []
        self.separator_before = None
        for index, item in enumerate(self._items):
            if (index and not self.plan.compact and self.settings["show_separator"]
                    and (self.art.get(item.key) == "app-settings" or
                         (item.region == model.REGION_TRASH and "settings" not in self.apps))):
                line = separator()
                line.set_margin_start(5)
                line.set_margin_end(6)
                self.box.append(line)
                self.separator_before = index
            widget = self._build_item(item, model.ItemSlot(index, 0, self.plan.icon))
            if self.plan.mode != "classic":
                widget.set_overflow(Gtk.Overflow.VISIBLE)
            widget.set_size_request(self.plan.stride, max(self.plan.hit, self.plan.icon + 12))
            self.box.append(widget)
            self._buttons.append(widget)
        self._painted_items = self._items
        self._painted_style = style
        self._fit_to_screen()
        self._queue_icon_positions()
        if self._xid:
            self.place()
            if self.window.get_visible() and self.plan.surface != previous.surface:
                self._strut(True)

    def _item_icon(self, item):
        if item.key in self.art:
            return icon(self.art[item.key], self.plan.icon)
        return super()._item_icon(item)

    def _build_item_content(self, item):
        overlay = super()._build_item_content(item)
        overlay.get_child().set_valign(Gtk.Align.CENTER)
        overlay.get_child().set_halign(Gtk.Align.CENTER)
        if self.plan.mode != "classic":
            overlay.set_overflow(Gtk.Overflow.VISIBLE)
            overlay.get_child().add_css_class("dock-art")
            overlay.get_child().set_can_target(False)
        return overlay

    def open_app(self, name):
        entry = self.apps.get(name)
        if not entry:
            return self._unavailable()
        item = next((i for i in self._items if i.key == entry.app_id), None)
        if item:
            return self._on_item_clicked(None, item)
        return self._launch_item(entry.app_id, entry.exec_argv)

    def _unavailable(self):
        self.catalog_watch.request()
        grid = getattr(self.desktop, "grid", None)
        if grid:
            grid.notice("应用已更改或不可用，请重新选择")
        return False

    def _launch_item(self, key, argv):
        if key == model.TRASH_KEY:
            return super()._launch_item(key, argv)
        entry = next((e for e in self._entries if e.app_id == key and e.exec_argv == argv), None)
        if entry and catalog27.launch(launcher_model.app_from_entry(entry)):
            return True
        return self._unavailable()

    def _on_item_clicked(self, widget, item):
        if not item.running and not item.overflow and not item.invalid:
            if self._busy.get(item.key, 0) > time.monotonic():
                return model.ACTION_NONE
            self._busy[item.key] = time.monotonic() + 1.5
            if widget:
                widget.add_css_class("starting")
                GLib.timeout_add(1500, widget.remove_css_class, "starting")
        return super()._on_item_clicked(widget, item)

    def _strut(self, visible):
        reserve = visible and self._fullscreen_input is None
        values = self.plan.strut(self.window.get_scale_factor()) if reserve else [0] * 12
        return x11.write_cardinal_array(self._xid, dock.NET_WM_STRUT_PARTIAL, values)

    def _queue_icon_positions(self):
        # Reordering and overflow can change allocations. Wait one layout
        # pass and publish once per batch, never tick while the Dock is idle.
        # A second app can arrive during the first frame callback. Wait
        # for allocation of the *replacement* buttons in that case too.
        self._anchor_needs_layout = True
        if self._anchor_tick is not None:
            return

        def after_layout(surface, _clock):
            if self._anchor_needs_layout:
                self._anchor_needs_layout = False
                return True
            self._anchor_tick = None
            self._publish_icon_positions()
            return False

        self._anchor_tick = self.window.add_tick_callback(after_layout)

    def _publish_icon_positions(self):
        if not self._display or not self._lib or not self.window.get_mapped():
            return
        scale = self.window.get_scale_factor()
        ox, oy = self.plan.surface[:2]
        current = {}
        for widget, item in zip(self._buttons, self._items):
            ok, box = widget.compute_bounds(self.window)
            if not ok or box.get_width() < 1 or box.get_height() < 1:
                continue
            rect = (round((ox + box.get_x()) * scale), round((oy + box.get_y()) * scale),
                    round(box.get_width() * scale), round(box.get_height() * scale))
            for app in item.folded if item.overflow else (item,):
                for xid in app.xids:
                    if xid:
                        current[xid] = rect
        changed = [(xid, rect) for xid, rect in current.items() if self._icon_rects.get(xid) != rect]
        if changed:
            with x11._XErrorTrap(self._lib, self._display):
                for xid, rect in changed:
                    if not dock.set_cardinal_array(self._display, self._lib, xid, "_NET_WM_ICON_GEOMETRY", rect):
                        current.pop(xid, None)
        self._icon_rects = current
        self._drain_buffered_updates()

    def _drain_buffered_updates(self):
        # The XSync in _XErrorTrap can move a second root notification
        # from the connection fd to Xlib's private queue. A GLib fd watch
        # alone will not wake again until another unrelated X event.
        if self._display and self._event_source and self._lib.XPending(self._display):
            self._on_x_events(None, None)

    def place(self):
        self._queue_icon_positions()
        return position(self.window, self.plan.surface)

    def set_visible(self, visible):
        if not visible:
            self._strut(False)
            for popover in self._popovers():
                popover.popdown()
            for surface in self.surfaces:
                surface.set_visible(False)
        else:
            self._place_all()
            Gdk.Display.get_default().sync()
            if self._fullscreen_input:
                for surface in self.surfaces:
                    x11.raise_window(surface.ming_xid)
        return True

    def _place_all(self):
        for surface, rect in zip(self.surfaces, self.plan.rectangles):
            if not surface.get_realized():
                map_surface(surface, rect)
            else:
                surface.set_visible(True)
                position(surface, rect)
        self._strut(True)

    def _read_windows(self):
        if not self._open_display():
            return []
        with x11._XErrorTrap(self._lib, self._display):
            result = super()._read_windows()
        self._drain_buffered_updates()
        return result

    def _check_screen(self):
        monitor = dock.monitor_geometry()
        scale = self.window.get_scale_factor()
        if monitor != self.monitor or scale != self._scale:
            self.monitor = monitor
            self._scale = scale
            self._reflow()
        app = self.application
        service = app.shell_service
        if not self._display or not service:
            return True
        # F11 不一定改变 _NET_ACTIVE_WINDOW，检测当前前台窗口自身的状态属性。
        with x11._XErrorTrap(self._lib, self._display):
            active = self._read_active()
            states = dock.get_property(self._display, self._lib, active, dock.NET_WM_STATE)[2]
            full = dock._intern(self._display, self._lib, "_NET_WM_STATE_FULLSCREEN") in states
        current = self._fullscreen_input
        if (current.xid if current else 0) == (active if full else 0):
            return True
        self._end_fullscreen()
        state = app.shell_state
        if bool(state.fullscreen_count) != full:
            state.fullscreen_count = int(full)
            if app.notifications:
                app.notifications.set_fullscreen(full)
        if full:
            self._fullscreen_input = FullscreenInput(self._lib, active)
            self._hover_timer = GLib.timeout_add(50, self._sample_edge)
        elif state.dock_visible and service.visibility.intent:
            # 退出全屏时临时浮层可能仍然可见。即使不必重新 map，也要恢复工作区。
            self._strut(True)
        self._set_actual(service.visibility.intent and not full)
        return True

    def _end_fullscreen(self):
        if self._hover_timer:
            GLib.source_remove(self._hover_timer)
            self._hover_timer = None
        if self._fullscreen_input:
            self._fullscreen_input.close()
            self._fullscreen_input = None
        self.reveal = Reveal(edge_enabled=self.reveal.edge_enabled)

    def _set_actual(self, visible):
        app = self.application
        service = app.shell_service
        if app.shell_state.dock_visible != visible and app.apply_set_dock_visible(visible):
            service.visibility.visible = visible
            service.emit_visibility_signal("DockVisibilityChanged", visible)
        if self._fullscreen_input:
            self._fullscreen_input.bind_escape(app.shell_state.dock_visible)

    def toggle_fullscreen(self):
        # 快捷键可能恰好在 F11 之后、下一次属性检查之前到达。
        self._check_screen()
        if not self._fullscreen_input:
            return False
        if self.application.shell_state.locked:
            return True
        if self.reveal.visible:
            self.reveal.dismiss()
        else:
            self.reveal.show()
        self._set_actual(self.reveal.visible)
        return True

    def _popovers(self):
        yield from (self.status.center, self.status.history, self.status.updates)
        for widget in self._buttons:
            popover = getattr(widget, "_dock_popover", None)
            if popover:
                yield popover
        overflow = getattr(self, "_overflow_popover", None)
        if overflow:
            yield overflow

    def _interacting(self):
        launcher = self.application.launcher
        return (self._drag_pin is not None
                or (launcher and launcher.visible)
                or self.status.power.window.get_visible()
                or (self.status.clipboard_panel and self.status.clipboard_panel.window.get_visible())
                or (self.overview and self.overview.window.get_visible())
                or any(p.get_mapped() for p in self._popovers()))

    def _keyboard_targets(self):
        for row in (self.left_box, self.box, self.status.signals, self.status.row):
            widget = row.get_first_child()
            while widget:
                if isinstance(widget, Gtk.Button) and widget.get_mapped() and widget.is_sensitive():
                    yield widget
                widget = widget.get_next_sibling()

    @staticmethod
    def _focus_button(widget):
        host = widget.get_root()
        host.set_can_focus(True)
        focus_window(host)
        return widget.grab_focus()

    def _desktop_key(self, keys, key, code, mods):
        if key != Gdk.KEY_F6 or not self.window.get_mapped():
            return False
        focus = self.desktop.window.get_focus()
        if focus and focus.get_ancestor(Gtk.Popover):
            return False
        if getattr(getattr(self.application, "shell_state", None), "locked", False):
            return False
        return self._focus_button(self.left_box.get_first_child())

    def _overlay_key(self, keys, key, code, mods):
        focus = keys.get_widget().get_focus()
        if focus and focus.get_ancestor(Gtk.Popover):
            return False
        if key == Gdk.KEY_Escape and self.reveal.visible:
            self.reveal.dismiss()
            self._set_actual(False)
            return True
        if key in (Gdk.KEY_Escape, Gdk.KEY_F6) and self.desktop:
            focus_window(self.desktop.window)
            return True
        if key in (Gdk.KEY_Menu, Gdk.KEY_F10) and focus in self._buttons:
            popover = getattr(focus, "_dock_popover", None)
            if popover and (key == Gdk.KEY_Menu or mods & Gdk.ModifierType.SHIFT_MASK):
                item = self._items[self._buttons.index(focus)]
                self._on_right_click(None, 1, focus.get_width() // 2, 0, item, popover)
                return True
        if key not in (Gdk.KEY_Left, Gdk.KEY_Right, Gdk.KEY_Tab, Gdk.KEY_ISO_Left_Tab,
                       Gdk.KEY_Home, Gdk.KEY_End):
            return False
        targets = list(self._keyboard_targets())
        if not targets:
            return False
        index = targets.index(focus) if focus in targets else -1
        backwards = key in (Gdk.KEY_Left, Gdk.KEY_ISO_Left_Tab) or (
            key == Gdk.KEY_Tab and mods & Gdk.ModifierType.SHIFT_MASK)
        index += -1 if backwards else 1
        if key in (Gdk.KEY_Home, Gdk.KEY_End):
            index = 0 if key == Gdk.KEY_Home else -1
        return self._focus_button(targets[index % len(targets)])

    def _sample_edge(self):
        source = self._fullscreen_input
        if self.application.shell_state.locked or source.escape_pressed():
            self.reveal.dismiss()
        elif self.reveal.visible or self.reveal.edge_enabled:
            self.reveal.sample(GLib.get_monotonic_time() // 1000, self.monitor, self.plan,
                               source.pointer(self.window.get_scale_factor()), self._interacting())
        self._set_actual(self.reveal.visible)
        return True

    def present(self):
        labels = {"files": "我的存储", "store": "应用商店", "tea": "铭荼"}
        visible = {app.app_id: app for app in launcher_model.build_apps(
            [entry for entry in self._entries if launcher_model.available(entry)])}
        primary = {entry.app_id: name for name, entry in self.apps.items()
                   if name in ("files", "world", "store", "tea")}
        shortcuts = []
        for key in install_shortcuts.default_ids(visible):
            app = visible[key]
            name = primary.get(key)
            if name:
                shortcuts.append((key, labels.get(name, app.name), lambda n=name: self.open_app(n)))
            else:
                # Dispatch through the current catalog, not a stale Exec from startup.
                shortcuts.append((key, app.name,
                    lambda k=key: catalog27.launch(self.desktop.grid.catalog.get(k))))
        self.refresh()
        self.desktop = DesktopLayer(self.status.settings, shortcuts, self.monitor, art=self.art,
                                    reserve=self.plan.reserve)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._desktop_key)
        self.desktop.window.add_controller(keys)
        if self.desktop.grid:
            self.desktop.grid.update_catalog(self._entries, redraw=True)
        for surface, rect in zip(self.surfaces, self.plan.rectangles):
            map_surface(surface, rect)
        self._xid = self.window.ming_xid
        self._scale = self.window.get_scale_factor()
        self._queue_icon_positions()
        self._override_redirect = True
        self._strut(True)
        self.subscribe()
        self._timer = GLib.timeout_add(350, self._check_screen)
        return True

    def stop(self):
        if self._anchor_tick is not None:
            self.window.remove_tick_callback(self._anchor_tick)
            self._anchor_tick = None
        self.catalog_watch.close()
        if self.preview:
            self.preview.close()
        if self._text_listener is not None:
            self._text_settings.disconnect(self._text_listener)
            self._text_listener = None
        if self._text_pending:
            GLib.source_remove(self._text_pending)
            self._text_pending = None
        self._end_fullscreen()
        if self._timer:
            GLib.source_remove(self._timer)
            self._timer = None
        if self._xid:
            self._strut(False)
        if self.overview is not None:
            self.overview.stop()
        self.status.stop_controls()
        for surface in self._windows:
            surface.destroy()
        if self.desktop:
            self.desktop.window.destroy()
        return super().stop()
