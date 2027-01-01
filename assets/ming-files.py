#!/usr/bin/env python3
"""Ming Files, a GTK4/libadwaita file manager backed by Gio/GVfs."""

import argparse
from datetime import datetime
import errno
import importlib.util
import os
from pathlib import Path
import sys
import threading


def _touch_keyboard(entry):
    # Never load code from the file location being browsed. Older systems
    # without the first-boot controls retain the original entry widgets.
    path = Path("/usr/lib/ming-os/lightdm27/touch27.py")
    if not path.is_file():
        return None
    seat = entry.get_display().get_default_seat()
    if not seat or not any(d.get_source() == Gdk.InputSource.TOUCHSCREEN
                           for d in seat.get_devices(Gdk.SeatCapabilities.TOUCH)):
        return None
    spec = importlib.util.spec_from_file_location("ming_touch27", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.keyboard(entry)


def _dialog_input(entry):
    keyboard = _touch_keyboard(entry)
    if keyboard is None:
        return entry
    entry.set_hexpand(True)
    row = Gtk.Box()
    row.append(entry)
    keyboard.set_margin_end(18)
    row.append(keyboard)
    return row


def _sound_feedback_module():
    """Optional native session audio; predecessor/partial installs stay silent."""
    try:
        source = Path(__file__).resolve()
        local = source.parents[1] / "desktop/shell"
        base = local if (local / "ming_shell/sound_events27.py").is_file() else Path("/usr/lib/ming-os")
        if not (base / "ming_shell/sound_events27.py").is_file():
            return None
        if str(base) not in sys.path:
            sys.path.insert(0, str(base))
        from ming_shell import sound_events27
        return sound_events27
    except (ImportError, OSError, RuntimeError, AttributeError):
        return None


def _optional_feedback(event):
    try:
        module = _sound_feedback_module()
        if module is not None:
            module.request(event)
    except Exception:
        # Feedback is deliberately not a prerequisite for the user's task.
        pass


VERSION = "27.0.0"


def _load_ui_tokens():
    """Load the shared visual contract without importing the hyphenated module."""
    path = Path(__file__).with_name("ming-ui-tokens.py")
    try:
        spec = importlib.util.spec_from_file_location("ming_ui_tokens", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return dict(module.TOKENS)
    except (OSError, ImportError, AttributeError):
        return {"canvas": "#F4F7F3", "surface": "#FFFFFF", "surface_subtle": "#EEF5F1",
                "accent": "#2F8A7D", "text": "#1B2320", "muted": "#5B6B64",
                "border": "#D7E4DE", "focus": "#3AAE99"}


MING_UI_TOKENS = _load_ui_tokens()


def _load_module(filename):
    candidates = [
        Path(__file__).with_name(filename),
        Path("/usr/local/lib/ming-os") / filename,
    ]
    model_path = next((path for path in candidates if path.is_file()), None)
    if model_path is None:
        raise RuntimeError("Ming Files model is not installed")
    spec = importlib.util.spec_from_file_location(model_path.stem.replace("-", "_"), model_path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


MODEL = _load_module("ming-files-model.py")
STORAGE = _load_module("ming-storage27.py")
try:
    DISKS = _load_module("ming_storage_disks.py")
except (ImportError, OSError, RuntimeError):
    DISKS = None  # Older partial updates still have the GIO sidebar.
try:
    OFFICE = _load_module("ming-office-templates.py")
except (RuntimeError, OSError, ImportError):
    OFFICE = None  # A partially updated image must still browse and create ordinary files.
CancellationToken = MODEL.CancellationToken

try:
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    gi.require_version("Gio", "2.0")
    from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk

    GTK_AVAILABLE = True
    GTK_IMPORT_ERROR = None
except (ImportError, ValueError) as error:
    GTK_AVAILABLE = False
    GTK_IMPORT_ERROR = error


LOCATION_NAMES = {"Home": "首页", "Desktop": "桌面", "Documents": "文档", "Pictures": "图片",
                  "Downloads": "下载", "Trash": "回收站"}


FILE_TYPE_NAMES = {
    "text/plain": "纯文本",
    "text/markdown": "Markdown 文档",
    "text/csv": "CSV 表格",
    "application/pdf": "PDF 文档",
    "application/zip": "ZIP 压缩包",
    "image/png": "PNG 图片",
    "image/jpeg": "JPEG 图片",
}


CATEGORIES = (
    ("pictures", "图片", "image-x-generic-symbolic", "blue"),
    ("videos", "视频", "video-x-generic-symbolic", "purple"),
    ("documents", "文档", "text-x-generic-symbolic", "green"),
    ("music", "音乐", "audio-x-generic-symbolic", "pink"),
    ("downloads", "下载", "folder-download-symbolic", "blue"),
    ("packages", "安装包", "package-x-generic-symbolic", "orange"),
    ("all", "所有文件", "folder-open-symbolic", "green"),
)


def user_media_locations(home, media_base=Path("/media")):
    """Return safe, user-visible data entries created by the mount helper."""
    root = Path(media_base) / Path(home).name
    try:
        return sorted(
            (entry for entry in root.iterdir() if entry.is_dir()),
            key=lambda entry: entry.name.casefold(),
        )
    except OSError:
        return []


def storage_error_text(error):
    """Keep system paths and untranslated I/O diagnostics out of dialogs."""
    if isinstance(error, FileExistsError):
        return "已出现同名项目，未覆盖原有文件。请重新预览副本名称。"
    if isinstance(error, FileNotFoundError):
        return "找不到文件或存储空间。请检查文件位置和磁盘连接。"
    if isinstance(error, PermissionError):
        return "没有访问权限。请检查文件和保存位置的权限。"
    if isinstance(error, OSError):
        if error.errno in (errno.ENOSPC, errno.EDQUOT):
            return "空间不足。请清理大文件后重试，或用“复制到…”另选位置。"
        if error.errno == errno.ENAMETOOLONG:
            return "副本名称过长，请缩短文件名后重试。"
        if error.errno == errno.EROFS:
            return "保存位置已变为只读。请检查磁盘或另选位置。"
    if isinstance(error, ValueError):
        return str(error)
    return "无法完成操作。请检查磁盘连接、剩余空间和访问权限。"


if GTK_AVAILABLE:
    class FileObject(GObject.Object):
        def __init__(self, item):
            super().__init__()
            self.item = item


    class MingFiles(Adw.ApplicationWindow):
        def __init__(self, application, initial_uri=None):
            super().__init__(application=application, title="Ming 文件")
            self.set_icon_name("ming-files")
            screen = self.get_display().get_monitors().get_item(0).get_geometry()
            self.set_default_size(min(1010, screen.width - 64), min(668, screen.height - 124))
            self.set_size_request(620, 440)
            self.add_css_class("ming-window-surface")
            if os.environ.get("MING_LOW_RESOURCE") == "1":
                self.add_css_class("ming-low-resource")
            if os.environ.get("MING_REDUCED_MOTION") == "1":
                self.add_css_class("ming-reduced-motion")
            self.model = MODEL.create_runtime_model(
                STORAGE.HOME, STORAGE, Path(GLib.get_user_data_dir()))
            self.star_file = self.model.data_dir / "ming-os/files-stars.json"
            self.special = {}
            self.on_home = False
            self.query_token = None
            self.query_generation = 0
            self.operation_token = None
            self.clipboard_uri = None
            self.clipboard_cut = False
            self.active_search = ""
            self.has_location = False
            self.pending_query = False
            self.pending_search = False
            self.current_popover = None
            self.volume_monitor = Gio.VolumeMonitor.get()
            self.volume_signal_ids = []
            self._disk_snapshot = None
            self._disk_loading = self._disk_again = False
            self._disk_guards = {}
            self._readonly_points = set()
            self._disk_signals = []
            self._volume_source = None
            self._volume_reload = False
            self._watchers_stopped = False
            self.media_root_monitor = None
            self.user_media_monitor = None
            self._build_ui()
            self._watch_volumes()
            self._watch_block_devices()
            self._watch_user_media()
            self.refresh_sidebar()
            self.connect("close-request", self._stop_watchers)
            self.reload(initial_uri)

        def _stop_watchers(self, *_args):
            self._watchers_stopped = True
            self._volume_reload = False
            if self._volume_source is not None:
                GLib.source_remove(self._volume_source)
                self._volume_source = None
            if self.query_token:
                self.query_token.cancel()
            if self.operation_token:
                self.operation_token.cancel()
                self.operation_token = None
            for signal in self.volume_signal_ids:
                self.volume_monitor.disconnect(signal)
            self.volume_signal_ids.clear()
            for connection, signal in getattr(self, "_disk_signals", ()):
                connection.signal_unsubscribe(signal)
            self._disk_signals = []
            for monitor in (self.media_root_monitor, self.user_media_monitor):
                if monitor:
                    monitor.cancel()
            return False

        def _build_ui(self):
            self.toast_overlay = Adw.ToastOverlay()
            self.split = Adw.NavigationSplitView(min_sidebar_width=155, max_sidebar_width=196,
                                                 sidebar_width_fraction=.195)
            self.toast_overlay.set_child(self.split)
            self.set_content(self.toast_overlay)

            sidebar_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            sidebar_box.add_css_class("ming-sidebar")
            sidebar_header = Adw.HeaderBar()
            brand = Gtk.Box(spacing=10)
            mark = Path("/usr/lib/ming-os/ming_shell/art27/app-files.svg")
            folder = Gtk.Image.new_from_file(str(mark)) if mark.is_file() else Gtk.Image(icon_name="folder")
            folder.set_pixel_size(30)
            folder.set_valign(Gtk.Align.CENTER)
            brand.append(folder)
            brand.append(Gtk.Label(label="Ming 文件", css_classes=["title-3"]))
            sidebar_header.set_title_widget(Gtk.Box())
            sidebar_header.pack_start(brand)
            sidebar_box.append(sidebar_header)
            self.sidebar = Gtk.ListBox()
            self.sidebar.set_selection_mode(Gtk.SelectionMode.SINGLE)
            self.sidebar.add_css_class("navigation-sidebar")
            self.sidebar.connect("row-activated", self._on_sidebar_activated)
            sidebar_scroll = Gtk.ScrolledWindow()
            sidebar_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            sidebar_scroll.set_child(self.sidebar)
            sidebar_scroll.set_vexpand(True)
            sidebar_box.append(sidebar_scroll)
            self.trash_list = Gtk.ListBox(css_classes=["navigation-sidebar", "trash-list"])
            self.trash_list.append(self._sidebar_row(
                LOCATION_NAMES["Trash"], "user-trash-symbolic", MODEL.TRASH_URI))
            self.trash_list.connect("row-activated", self._on_sidebar_activated)
            sidebar_box.append(self.trash_list)
            self.split.set_sidebar(
                Adw.NavigationPage(title="位置", child=sidebar_box)
            )

            content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            content.add_css_class("ming-content")
            header = Adw.HeaderBar()
            try:
                spec = importlib.util.spec_from_file_location(
                    "ming_window_controls", "/usr/local/lib/ming-os/ming-cursors27/window_controls.py")
                csd = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(csd)
                csd.attach(self, sidebar_header, header)
            except (ImportError, OSError, AttributeError):
                pass
            content.append(header)

            self.back_button = self._icon_button("go-previous-symbolic", "后退")
            self.back_button.set_sensitive(False)
            self.back_button.connect("clicked", lambda _button: self.go_history("back"))
            header.pack_start(self.back_button)
            self.forward_button = self._icon_button("go-next-symbolic", "前进")
            self.forward_button.set_sensitive(False)
            self.forward_button.connect("clicked", lambda _button: self.go_history("forward"))
            header.pack_start(self.forward_button)
            self.up_button = self._icon_button("go-up-symbolic", "上级目录")
            self.up_button.set_sensitive(False)
            self.up_button.connect("clicked", lambda _button: self.go_history("up"))
            header.pack_start(self.up_button)
            self.loading = Gtk.Spinner(visible=False, tooltip_text="正在读取文件…")
            header.pack_start(self.loading)

            self.search = Gtk.SearchEntry(placeholder_text="搜索文件名，按回车")
            self.search.set_tooltip_text("搜索当前位置及子文件夹中的文件名（Ctrl+F）")
            self.search.update_property([Gtk.AccessibleProperty.LABEL], ["搜索文件名"])
            self.search.set_hexpand(True)
            self.search.set_width_chars(1)
            self.search.set_max_width_chars(28)
            self.search.connect("activate", lambda entry: self._begin_search(entry.get_text()))
            self.search.connect("stop-search", lambda _entry: self._clear_search())
            self.search.connect("notify::text", self._on_search_text_changed)
            field = Gtk.Box(width_request=300, valign=Gtk.Align.CENTER, css_classes=["search-field"])
            field.append(self.search)
            key_hint = Gtk.Label(label="Ctrl + F", css_classes=["search-key"])
            keyboard = _touch_keyboard(self.search)
            if keyboard is None:
                field.append(key_hint)
                self.search.connect("notify::text", lambda entry, *_: key_hint.set_visible(not entry.get_text()))
            else:
                field.append(keyboard)
                submit = Gtk.Button(icon_name="system-search-symbolic", tooltip_text="开始搜索",
                                    width_request=44, height_request=44)
                submit.connect("clicked", lambda *_: self._begin_search(self.search.get_text()))
                field.append(submit)
                for control in (keyboard, submit):
                    self.search.bind_property("sensitive", control, "sensitive", GObject.BindingFlags.SYNC_CREATE)
            header.pack_start(field)
            header.set_title_widget(Gtk.Box())
            small = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 880px"))
            small.add_setter(field, "width-request", 154)
            small.add_setter(key_hint, "visible", False)
            self.add_breakpoint(small)

            self.list_toggle = Gtk.ToggleButton(icon_name="view-list-symbolic")
            self.list_toggle.set_tooltip_text("列表视图")
            self.list_toggle.update_property([Gtk.AccessibleProperty.LABEL], ["列表视图"])
            self.list_toggle.add_css_class("flat")
            self.list_toggle.set_active(True)
            self.list_toggle.connect(
                "toggled",
                lambda button: self.set_view("list") if button.get_active() else None,
            )
            header.pack_end(self.list_toggle)
            self.grid_toggle = Gtk.ToggleButton(icon_name="view-grid-symbolic")
            self.grid_toggle.set_tooltip_text("网格视图")
            self.grid_toggle.update_property([Gtk.AccessibleProperty.LABEL], ["网格视图"])
            self.grid_toggle.add_css_class("flat")
            self.grid_toggle.set_group(self.list_toggle)
            self.grid_toggle.connect(
                "toggled",
                lambda button: self.set_view("grid") if button.get_active() else None,
            )
            header.pack_end(self.grid_toggle)
            header.pack_end(self._build_menu())

            crumb_scroll = Gtk.ScrolledWindow()
            crumb_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
            crumb_scroll.add_css_class("ming-breadcrumb-scroll")
            self.crumb_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
            self.crumb_box.set_margin_start(10)
            self.crumb_box.set_margin_end(10)
            self.crumb_box.set_margin_top(6)
            self.crumb_box.set_margin_bottom(6)
            crumb_scroll.set_child(self.crumb_box)
            location_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
            location_bar.add_css_class("ming-location-bar")
            crumb_scroll.set_hexpand(True)
            location_bar.append(crumb_scroll)
            self.location_button = self._icon_button("folder-open-symbolic", "前往位置（Ctrl+L）")
            self.location_button.connect("clicked", lambda _button: self._show_location_dialog())
            location_bar.append(self.location_button)
            self.location_bar = location_bar
            content.append(location_bar)

            summary_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            summary_bar.add_css_class("ming-summary")
            self.summary = Gtk.Label(xalign=0, ellipsize=3, hexpand=True)
            self.summary.add_css_class("heading")
            summary_bar.append(self.summary)
            self.summary_detail = Gtk.Label(ellipsize=3)
            self.summary_detail.add_css_class("dim-label")
            summary_bar.append(self.summary_detail)
            self.clear_button = Gtk.Button(label="清除搜索")
            self.clear_button.add_css_class("flat")
            self.clear_button.set_visible(False)
            self.clear_button.connect("clicked", lambda _button: self._clear_search())
            summary_bar.append(self.clear_button)
            self.summary_bar = summary_bar
            content.append(summary_bar)
            self.home_page = Gtk.ScrolledWindow(vexpand=True, visible=False)
            self.home_page.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            content.append(self.home_page)
            keys = Gtk.EventControllerKey()
            keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
            keys.connect("key-pressed", self._on_key_pressed)
            self.add_controller(keys)

            self.store = Gio.ListStore(item_type=FileObject)
            self.selection = Gtk.SingleSelection(model=self.store)
            self.selection.set_autoselect(False)
            self.selection.set_can_unselect(True)
            self.view_stack = Gtk.Stack()
            self.view_stack.set_vexpand(True)
            self.list_view = Gtk.ListView(
                model=self.selection, factory=self._make_list_factory()
            )
            self.list_view.set_single_click_activate(False)
            self.list_view.connect("activate", self._on_item_activated)
            list_scroll = Gtk.ScrolledWindow(child=self.list_view)
            # Attach the empty-area gesture to the actual view as well as its
            # scroller.  GTK4 may stop propagation at the viewport, which
            # otherwise makes right-click on blank space a no-op.
            self._attach_background_gestures(self.list_view)
            self._attach_background_gestures(list_scroll)
            self.view_stack.add_named(list_scroll, "list")
            self.grid_view = Gtk.GridView(
                model=self.selection, factory=self._make_grid_factory()
            )
            self.grid_view.set_max_columns(10)
            self.grid_view.set_min_columns(2)
            self.grid_view.set_single_click_activate(False)
            self.grid_view.connect("activate", self._on_item_activated)
            grid_scroll = Gtk.ScrolledWindow(child=self.grid_view)
            self._attach_background_gestures(self.grid_view)
            self._attach_background_gestures(grid_scroll)
            self.view_stack.add_named(grid_scroll, "grid")
            self.view_stack.set_visible_child_name("list")
            self.view_stack.add_css_class("ming-file-view")
            content.append(self.view_stack)

            self.empty_state = Adw.StatusPage(
                icon_name="folder-symbolic",
                title="这个文件夹是空的",
                description="文件会显示在这里",
            )
            self.empty_state.set_visible(False)
            self.empty_kind = "loading"
            self.empty_state.add_css_class("compact")
            self.empty_state.set_vexpand(True)
            self.empty_action = Gtk.Button(halign=Gtk.Align.CENTER)
            self.empty_action.add_css_class("pill")
            self.empty_action.add_css_class("ming-empty-action")
            self.empty_action.connect("clicked", lambda _button: self._use_empty_action())
            self.empty_state.set_child(self.empty_action)
            self._attach_background_gestures(self.empty_state)
            content.append(self.empty_state)
            self._show_empty_state("loading")

            self.progress_revealer = Gtk.Revealer()
            progress_box = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL, spacing=10
            )
            progress_box.add_css_class("ming-progress")
            self.progress_label = Gtk.Label(label="正在处理文件", xalign=0)
            self.progress_label.set_hexpand(True)
            progress_box.append(self.progress_label)
            self.progress = Gtk.ProgressBar()
            self.progress.set_size_request(220, -1)
            progress_box.append(self.progress)
            cancel = self._icon_button("process-stop-symbolic", "取消操作")
            cancel.connect("clicked", self._cancel_operation)
            progress_box.append(cancel)
            self.progress_revealer.set_child(progress_box)
            content.append(self.progress_revealer)

            self.split.set_content(
                Adw.NavigationPage(title="文件", child=content)
            )

        @staticmethod
        def _icon_button(icon_name, tooltip):
            button = Gtk.Button(icon_name=icon_name)
            button.set_tooltip_text(tooltip)
            button.update_property([Gtk.AccessibleProperty.LABEL], [tooltip])
            button.add_css_class("flat")
            return button

        def _build_menu(self):
            menu_button = Gtk.MenuButton(icon_name="open-menu-symbolic")
            menu_button.set_tooltip_text("文件显示选项")
            menu_button.update_property([Gtk.AccessibleProperty.LABEL], ["文件显示选项"])
            popover = Gtk.Popover()
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            box.set_margin_top(10)
            box.set_margin_bottom(10)
            box.set_margin_start(12)
            box.set_margin_end(12)
            self.hidden_check = Gtk.CheckButton(label="显示隐藏文件")
            self.hidden_check.set_name("show-hidden")
            self.hidden_check.connect("toggled", self._on_hidden_toggled)
            box.append(self.hidden_check)
            box.append(Gtk.Separator())
            sort_label = Gtk.Label(label="排序", xalign=0)
            sort_label.add_css_class("dim-label")
            box.append(sort_label)
            self.sort_dropdown = Gtk.DropDown.new_from_strings(
                ["名称", "大小", "修改时间", "类型"]
            )
            self.sort_dropdown.connect("notify::selected", self._on_sort_changed)
            box.append(self.sort_dropdown)
            self.descending_check = Gtk.CheckButton(label="倒序")
            self.descending_check.connect("toggled", self._on_sort_changed)
            box.append(self.descending_check)
            box.append(Gtk.Separator())
            new_folder_button = Gtk.Button(label="新建文件夹")
            self.new_folder_button = new_folder_button
            new_folder_button.connect(
                "clicked", lambda _button: self._new_folder_dialog()
            )
            box.append(new_folder_button)
            self.paste_button = Gtk.Button(label="粘贴")
            self.paste_button.set_sensitive(False)
            self.paste_button.connect(
                "clicked", lambda _button: self._paste_clipboard()
            )
            box.append(self.paste_button)
            last_copy = Gtk.Button(label="上次复制到我的存储…")
            last_copy.connect("clicked", lambda *_: (popover.popdown(), self._last_copy()))
            box.append(last_copy)
            empty_button = Gtk.Button(label="清空回收站")
            empty_button.connect(
                "clicked", lambda _button: self._confirm_empty_trash()
            )
            self.empty_button = empty_button
            box.append(empty_button)
            refresh = Gtk.Button(label="刷新")
            refresh.connect("clicked", lambda *_: (popover.popdown(), self.refresh_sidebar(), self.reload()))
            box.append(refresh)
            popover.set_child(box)
            menu_button.set_popover(popover)
            return menu_button

        def _make_list_factory(self):
            factory = Gtk.SignalListItemFactory()
            factory.connect("setup", self._setup_list_cell)
            factory.connect("bind", self._bind_list_cell)
            return factory

        def _setup_list_cell(self, _factory, list_item):
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            row.set_margin_start(14)
            row.set_margin_end(14)
            row.set_margin_top(8)
            row.set_margin_bottom(8)
            row.icon = Gtk.Image(pixel_size=28)
            row.append(row.icon)
            row.name_label = Gtk.Label(xalign=0, ellipsize=3)
            row.name_label.set_hexpand(True)
            row.append(row.name_label)
            row.type_label = Gtk.Label(xalign=0, ellipsize=3, max_width_chars=18)
            row.type_label.add_css_class("dim-label")
            row.type_label.set_size_request(112, -1)
            row.append(row.type_label)
            row.size_label = Gtk.Label(xalign=1)
            row.size_label.add_css_class("dim-label")
            row.size_label.set_size_request(68, -1)
            row.append(row.size_label)
            self._attach_context_gestures(row)
            list_item.set_child(row)

        def _bind_list_cell(self, _factory, list_item):
            row = list_item.get_child()
            file_object = list_item.get_item()
            row.file_object = file_object
            item = file_object.item
            self._set_file_icon(row.icon, item)
            row.name_label.set_label(item.display_name)
            row.name_label.set_tooltip_text(item.display_name)
            description = FILE_TYPE_NAMES.get(item.content_type)
            if description is None and item.content_type:
                description = Gio.content_type_get_description(item.content_type)
            kind = "文件夹" if item.is_directory else description or ""
            if self.model.current_uri in STORAGE.TITLES:
                folder = self._folder_label(STORAGE.local_path(item.uri))
                row.type_label.set_label(folder)
                row.type_label.set_tooltip_text(folder + " · " + kind)
            else:
                row.type_label.set_label(kind)
                row.type_label.set_tooltip_text(kind)
            row.size_label.set_label("" if item.is_directory else self._format_size(item.size))

        def _make_grid_factory(self):
            factory = Gtk.SignalListItemFactory()
            factory.connect("setup", self._setup_grid_cell)
            factory.connect("bind", self._bind_grid_cell)
            return factory

        def _setup_grid_cell(self, _factory, list_item):
            tile = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            tile.add_css_class("ming-file-tile")
            tile.set_size_request(112, 112)
            tile.icon = Gtk.Image(pixel_size=48)
            tile.append(tile.icon)
            tile.name_label = Gtk.Label(
                xalign=0.5, justify=Gtk.Justification.CENTER, wrap=True, lines=2
            )
            tile.name_label.set_ellipsize(3)
            tile.append(tile.name_label)
            self._attach_context_gestures(tile)
            list_item.set_child(tile)

        def _bind_grid_cell(self, _factory, list_item):
            tile = list_item.get_child()
            file_object = list_item.get_item()
            tile.file_object = file_object
            self._set_file_icon(tile.icon, file_object.item)
            tile.name_label.set_label(file_object.item.display_name)
            tile.name_label.set_tooltip_text(file_object.item.display_name)

        @staticmethod
        def _set_file_icon(image, item):
            # Gio's model stores a serialized GIcon, not necessarily a single
            # theme name. Use only theme icons, never load a path from an icon.
            if item.is_directory:
                image.set_from_icon_name("folder-symbolic")
                return
            theme = Gtk.IconTheme.get_for_display(image.get_display())
            try:
                icon = Gio.Icon.new_for_string(item.icon_name)
            except GLib.Error:
                icon = None
            if isinstance(icon, Gio.ThemedIcon):
                for name in icon.get_names():
                    if theme.has_icon(name):
                        image.set_from_icon_name(name)
                        return
            fallback = "image-x-generic-symbolic" if (item.content_type or "").startswith("image/") else "text-x-generic-symbolic"
            image.set_from_icon_name(fallback)

        def _attach_context_gestures(self, widget):
            click = Gtk.GestureClick(button=3)
            click.connect(
                "pressed",
                lambda _gesture, _count, x, y: self._show_item_menu(widget, x, y),
            )
            widget.add_controller(click)

            def open_context(gesture, x, y):
                # The menu owns this contact after the hold threshold. Never
                # turn its release into a second tap on the original file.
                if gesture.set_state(Gtk.EventSequenceState.CLAIMED):
                    self._show_item_menu(widget, x, y)

            long_press = Gtk.GestureLongPress()
            long_press.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
            long_press.connect("pressed", open_context)
            widget.add_controller(long_press)

        def _attach_background_gestures(self, widget):
            """Offer file operations when the pointer is over an empty area."""
            def show_if_empty(_gesture, _count, x, y):
                if self._background_target_is_empty(widget, x, y):
                    self._show_background_menu(widget, x, y)

            def long_press_if_empty(_gesture, x, y):
                if self._background_target_is_empty(widget, x, y):
                    self._show_background_menu(widget, x, y)

            click = Gtk.GestureClick(button=3)
            click.set_propagation_phase(Gtk.PropagationPhase.BUBBLE)
            click.connect("pressed", show_if_empty)
            widget.add_controller(click)
            long_press = Gtk.GestureLongPress()
            long_press.set_propagation_phase(Gtk.PropagationPhase.BUBBLE)
            long_press.connect("pressed", long_press_if_empty)
            widget.add_controller(long_press)

        @staticmethod
        def _background_target_is_empty(widget, x, y):
            """Do not show a background menu when a file row owns the click."""
            try:
                picked = widget.pick(x, y, Gtk.PickFlags.DEFAULT)
            except (AttributeError, TypeError, ValueError):
                return True
            while picked is not None:
                if getattr(picked, "file_object", None) is not None:
                    return False
                picked = picked.get_parent()
            return True

        def _watch_block_devices(self):
            # GVfs intentionally omits some fixed disks. UDisks supplies
            # hotplug and mount changes without polling or starting a daemon.
            if DISKS is None:
                return

            def connected(_source, result):
                try:
                    bus = Gio.bus_get_finish(result)
                except GLib.Error:
                    return
                if self._watchers_stopped:
                    return

                def changed(_bus, _sender, path, _interface, member, _parameters, *_):
                    if member != "PropertiesChanged" or path.startswith("/org/freedesktop/UDisks2/block_devices/"):
                        self._queue_volume_refresh()

                for interface, name in (("ObjectManager", "InterfacesAdded"),
                                        ("ObjectManager", "InterfacesRemoved"),
                                        ("Properties", "PropertiesChanged")):
                    signal = bus.signal_subscribe("org.freedesktop.UDisks2",
                        "org.freedesktop.DBus." + interface, name, None, None,
                        Gio.DBusSignalFlags.NONE, changed)
                    self._disk_signals.append((bus, signal))
            Gio.bus_get(Gio.BusType.SYSTEM, None, connected)

        def _scan_disks(self):
            if DISKS is None or self._watchers_stopped:
                return
            if self._disk_loading:
                self._disk_again = True
                return
            self._disk_loading = True

            def finish(snapshot):
                self._disk_loading = False
                if self._watchers_stopped:
                    return False
                if self._disk_again:
                    self._disk_again = False
                    self._scan_disks()
                    return False
                self._disk_snapshot = snapshot
                self.refresh_sidebar(probe=False)
                if not self.pending_query and self.has_location and not self._live_location(self.model.current_uri):
                    self.navigate(STORAGE.HOME)
                return False

            def inspect():
                try:
                    snapshot = DISKS.snapshot()
                except Exception:
                    snapshot = None
                GLib.idle_add(finish, snapshot)
            threading.Thread(target=inspect, daemon=True).start()

        def _live_location(self, uri):
            if not self._disk_guards or not uri:
                return True
            try:
                DISKS.guard_location(STORAGE.local_path(uri), self._disk_guards)
                return True
            except (OSError, ValueError):
                self.toast("分区已离线或重新挂载。请在侧栏重新选择。")
                return False

        def _volume_row(self, item, mount):
            title = DISKS.sidebar_title(item)
            uri = Path(item["mountpoint"]).as_uri() if item["mountpoint"] else None
            row = self._sidebar_row(title, DISKS.VOLUME_ICONS[item["state"]], uri, mount)
            row.disk_entry = item
            row.disk_snapshot = self._disk_snapshot
            row.update_property([Gtk.AccessibleProperty.LABEL], [title])
            row.set_tooltip_text(item["path"] + " · " + item["reason"])
            status = {"available": "只读打开", "readonly": "只读", "mounted": "已挂载",
                      "system": "系统保留", "recovery": "恢复分区", "pool": "存储池",
                      "encrypted": "已加密", "blocked": "受限", "unknown": "未识别"}[item["state"]]
            if DISKS.preview_only(item):
                status = "只读预览"
            box = row.get_child()
            label = box.get_first_child().get_next_sibling()
            box.remove(label)
            details = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True)
            details.append(label)
            details.append(Gtk.Label(label=status + " · " + GLib.format_size(item["size"]),
                                     xalign=0, ellipsize=3, css_classes=["caption", "dim-label"]))
            box.insert_child_after(details, box.get_first_child())
            return row

        def refresh_sidebar(self, probe=True):
            if probe:
                self._scan_disks()
            focus = self.get_focus()
            previous = None
            if focus and focus.is_ancestor(self.sidebar):
                previous = focus if isinstance(focus, Gtk.ListBoxRow) else focus.get_ancestor(Gtk.ListBoxRow)
            while True:
                row = self.sidebar.get_row_at_index(0)
                if row is None:
                    break
                self.sidebar.remove(row)
            home = Path.home()
            for key, directory in (("Desktop", "DESKTOP"), ("Downloads", "DOWNLOAD"),
                                   ("Documents", "DOCUMENTS"), ("Pictures", "PICTURES")):
                path = GLib.get_user_special_dir(getattr(GLib.UserDirectory, "DIRECTORY_" + directory))
                self.special[key] = Path(path or home / key)
            for uri, icon in ((STORAGE.HOME, "user-home-symbolic"), (STORAGE.RECENT, "document-open-recent-symbolic"),
                              (STORAGE.STARRED, "starred-symbolic"), (STORAGE.ALL, "drive-harddisk-symbolic")):
                self.sidebar.append(self._sidebar_row(STORAGE.TITLES[uri], icon, uri))
            self._section("常用位置")
            for key, icon in (("Desktop", "user-desktop-symbolic"), ("Downloads", "folder-download-symbolic"),
                              ("Documents", "folder-documents-symbolic"), ("Pictures", "folder-pictures-symbolic")):
                self.sidebar.append(self._sidebar_row(LOCATION_NAMES[key], icon, self.special[key].as_uri()))
            if Path("/usr/local/bin/ming-storage-plan").is_file():
                self.sidebar.append(self._sidebar_row("磁盘与保存位置", "drive-harddisk-symbolic",
                                                      uri="ming:///storage-plan"))
            mounts = self.volume_monitor.get_mounts()
            by_point = {mount.get_root().get_path(): mount for mount in mounts}
            physical = DISKS.sidebar_volumes(self._disk_snapshot) if self._disk_snapshot else []
            if DISKS and not self._disk_loading and self._disk_snapshot is None:
                self._section("磁盘清单不可用 · F5 重试")
            # Small screens must show data before EFI, recovery and slot rows.
            physical.sort(key=lambda row: row[1]["state"] in ("system", "recovery", "pool"))
            devices = {item["path"] for _, item in physical}
            points = {item["mountpoint"] for _, item in physical if item["mountpoint"]}
            if any(not external for external, _ in physical):
                self._section("内置磁盘")
                for external, item in physical:
                    if not external:
                        self.sidebar.append(self._volume_row(item, by_point.get(item["mountpoint"])))
            separator = self._section("外接设备")
            for external, item in physical:
                if external:
                    self.sidebar.append(self._volume_row(item, by_point.get(item["mountpoint"])))
            mounted_volumes = set()
            mounted_uris = set()
            independent = []
            for mount in mounts:
                volume = mount.get_volume()
                if volume:
                    mounted_volumes.add(volume)
                mount_uri = mount.get_root().get_uri()
                mounted_uris.add(mount_uri)
                local = mount.get_root().get_path()
                device = volume.get_identifier("unix-device") if volume else None
                if local in points or device in devices or (device and self._disk_loading):
                    continue
                if local and (local in ("/", "/home", str(home), "/boot", "/boot/efi")
                              or local.startswith("/mnt/ming-storage/")):
                    continue
                if local and not self._external_volume(volume) and not local.startswith(("/media/", "/run/media/")):
                    independent.append(self._sidebar_row(mount.get_name(), "drive-harddisk-symbolic",
                                                         uri=mount_uri, mount=mount, volume=volume))
                    continue
                self.sidebar.append(
                    self._sidebar_row(
                        mount.get_name(),
                        "drive-removable-media-symbolic",
                        uri=mount_uri,
                        mount=mount,
                        volume=volume,
                    )
                )
            for volume in self.volume_monitor.get_volumes():
                device = volume.get_identifier("unix-device")
                if device in devices or (device and self._disk_loading):
                    continue
                if volume not in mounted_volumes and volume.get_mount() is None:
                    if self._external_volume(volume):
                        self.sidebar.append(self._sidebar_row(
                            volume.get_name(), "drive-removable-media-symbolic", volume=volume))
            if separator.get_next_sibling() is None:
                no_devices = Gtk.ListBoxRow(selectable=False, activatable=False)
                label = Gtk.Label(label="未连接设备", xalign=0, margin_start=14, margin_bottom=8)
                label.add_css_class("dim-label")
                no_devices.set_child(label)
                self.sidebar.append(no_devices)
            self._watch_user_media_directory()
            # Legacy live-media aliases must still point at a real mount.
            # A leftover /media directory is not evidence that a disk is online.
            media_locations = []
            try:
                table = STORAGE.mounts()
            except OSError:
                table = {}
            for location in (() if self._disk_loading else user_media_locations(home)):
                try:
                    actual = location.resolve(strict=True)
                except (OSError, RuntimeError):
                    continue
                if (actual in table and (location == actual or actual == Path("/run/live/medium"))
                        and str(actual) not in points
                        and actual.as_uri() not in mounted_uris and location.as_uri() not in mounted_uris):
                    media_locations.append(location)
            if media_locations or independent:
                self._section("已挂载数据")
                for entry in independent:
                    self.sidebar.append(entry)
                for location in media_locations:
                    self.sidebar.append(
                        self._sidebar_row(
                            location.name,
                            "drive-harddisk-symbolic",
                            uri=Gio.File.new_for_path(str(location)).get_uri(),
                        )
                    )

            self._sync_sidebar_selection()
            if previous:
                uri = getattr(previous, "location_uri", None)
                volume = getattr(previous, "volume_object", None)
                device = getattr(previous, "disk_entry", {}).get("path")
                row = self.sidebar.get_first_child()
                while row:
                    if ((device and getattr(row, "disk_entry", {}).get("path") == device)
                            or (uri and getattr(row, "location_uri", None) == uri)
                            or (volume and getattr(row, "volume_object", None) == volume)):
                        end = row.get_child().get_last_child()
                        if isinstance(focus, Gtk.Button) and isinstance(end, Gtk.Button):
                            end.grab_focus()
                        else:
                            row.grab_focus()
                        break
                    row = row.get_next_sibling()
                if row is None:
                    (self.sidebar.get_selected_row() or self.sidebar.get_row_at_index(0)).grab_focus()

        @staticmethod
        def _external_volume(volume):
            if not volume:
                return False
            drive = volume.get_drive()
            return volume.can_eject() or bool(drive and (drive.is_removable() or drive.is_media_removable()))

        def _section(self, text):
            header = Gtk.ListBoxRow(selectable=False, activatable=False)
            header.set_child(Gtk.Label(label=text, xalign=0, css_classes=["side-section"],
                                       margin_start=14, margin_top=17, margin_bottom=5))
            self.sidebar.append(header)
            return header

        def _sync_sidebar_selection(self):
            if self.has_location and self.model.current_uri == MODEL.TRASH_URI:
                self.trash_list.select_row(self.trash_list.get_row_at_index(0))
            else:
                self.trash_list.unselect_all()
            row = self.sidebar.get_first_child()
            selected = None
            while row:
                if getattr(row, "location_uri", None) == self.model.current_uri and self.has_location:
                    selected = row
                    break
                row = row.get_next_sibling()
            if selected:
                self.sidebar.select_row(selected)
            else:
                self.sidebar.unselect_all()

        def _sidebar_row(self, name, icon, uri=None, mount=None, volume=None):
            row = Gtk.ListBoxRow()
            row.location_uri = uri
            row.mount_object = mount
            row.volume_object = volume
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            box.set_margin_start(12)
            box.set_margin_end(8)
            box.set_margin_top(9)
            box.set_margin_bottom(9)
            box.append(Gtk.Image.new_from_icon_name(icon))
            label = Gtk.Label(label=name, xalign=0, ellipsize=3)
            label.set_hexpand(True)
            box.append(label)
            if mount and (mount.can_unmount() or mount.can_eject()):
                button = self._icon_button("media-eject-symbolic", "卸载或弹出")
                button.connect("clicked", lambda _button: self._show_mount_menu(row, button))
                box.append(button)
            row.set_child(box)
            return row

        def _watch_volumes(self):
            for signal in (
                "mount-added",
                "mount-removed",
                "volume-added",
                "volume-removed",
            ):
                self.volume_signal_ids.append(self.volume_monitor.connect(signal, self._queue_volume_refresh))

        def _queue_volume_refresh(self, *_args):
            # A single device can raise mount, volume and directory events.
            # Keep the first deadline so a continuous stream cannot starve the UI.
            if self._watchers_stopped:
                return
            self._volume_reload = True
            if self._volume_source is None:
                self._volume_source = GLib.timeout_add(85, self._volumes_changed)

        def _volumes_changed(self):
            self._volume_source = None
            if not self._watchers_stopped:
                self.refresh_sidebar()
                self._reload_changed_volumes()
            return False

        def _reload_changed_volumes(self):
            # Never cancel navigation or a search because a mount changed.
            # Completion of the newest query drains the pending refresh.
            if not self._volume_reload or self.pending_query or self._volume_source is not None:
                return
            self._volume_reload = False
            if self.has_location and self.model.current_uri in STORAGE.TITLES:
                self.reload()

        def _watch_user_media(self):
            try:
                media_root = Gio.File.new_for_path("/media")
                self.media_root_monitor = media_root.monitor_directory(
                    Gio.FileMonitorFlags.NONE, None)
                self.media_root_monitor.connect("changed", self._queue_volume_refresh)
            except GLib.Error:
                self.media_root_monitor = None
            self._watch_user_media_directory()

        def _watch_user_media_directory(self):
            if self.user_media_monitor is not None:
                return
            user_media = Path("/media") / Path.home().name
            if not user_media.is_dir():
                return
            try:
                media_root = Gio.File.new_for_path(str(user_media))
                self.user_media_monitor = media_root.monitor_directory(
                    Gio.FileMonitorFlags.NONE, None)
                self.user_media_monitor.connect("changed", self._queue_volume_refresh)
            except GLib.Error:
                self.user_media_monitor = None

        def _open_volume(self, before, item):
            if not item["mountpoint"] and not item["can_mount"]:
                self.toast(item["reason"])
                return
            if DISKS.preview_only(item):
                def preview(token, _progress):
                    DISKS.verify(before, item, DISKS.snapshot())
                    token.raise_if_cancelled()
                    return item["mountpoint"]

                def launch(point):
                    try:
                        Gio.Subprocess.new(["/usr/local/bin/ming-storage-plan", "--focus", point],
                                           Gio.SubprocessFlags.NONE)
                    except GLib.Error:
                        self.toast("只读预览组件不可用，请检查磁盘管理组件。")
                self._storage_task("正在核对分区", preview, launch)
                return

            def open_checked(confirmed):
                previous = self.model.current_uri

                def check(token, _progress):
                    point, mount = DISKS.open_location(before, item, confirmed)
                    token.raise_if_cancelled()
                    return Path(point), mount

                def show(result):
                    point, mount = result
                    if previous != self.model.current_uri:
                        return
                    self._disk_guards[point] = mount
                    if confirmed or item["state"] == "readonly":
                        self._readonly_points.add(point)
                    else:
                        self._readonly_points.discard(point)
                    self.navigate(point.as_uri())
                    self._scan_disks()
                self._storage_task("正在核对分区", check, show)

            if not item["can_mount"]:
                open_checked(False)
                return
            dialog = Adw.MessageDialog(transient_for=self, heading="只读打开此分区？",
                                       body=item["path"] + " · " + item["reason"] +
                                       "\n不解锁、不修复，也不授权自动保存。")
            dialog.add_response("cancel", "取消")
            dialog.add_response("open", "只读打开")
            dialog.set_default_response("cancel")
            dialog.set_close_response("cancel")
            dialog.connect("response", lambda _, key: open_checked(True) if key == "open" else None)
            dialog.present()

        def _on_sidebar_activated(self, _listbox, row):
            if getattr(row, "disk_entry", None):
                self._open_volume(row.disk_snapshot, row.disk_entry)
                return
            if getattr(row, "location_uri", None) == "ming:///storage-plan":
                Gio.Subprocess.new(["/usr/local/bin/ming-storage-plan"], Gio.SubprocessFlags.NONE)
                return
            if getattr(row, "location_uri", None):
                local = STORAGE.local_path(row.location_uri)
                if (local and str(local).startswith(("/mnt/", "/media/", "/run/media/"))
                        and Path("/usr/local/bin/ming-storage-plan").is_file()):
                    try:
                        actual = local.resolve(strict=True)
                        if local != actual and actual != Path("/run/live/medium"):
                            self.toast("挂载路径已改变，请按 F5 重新检测。")
                            return
                        entry = STORAGE.mounts().get(actual)
                    except (OSError, RuntimeError):
                        self.toast("挂载信息不可用，请刷新后再试。")
                        return
                    if not entry:
                        self.toast("挂载已失效，请按 F5 重新检测。")
                        return
                    if (entry and entry[2] in {"ntfs", "ntfs3", "fuseblk", "exfat", "vfat"}
                            and "rw" in entry[3]):
                        Gio.Subprocess.new(["/usr/local/bin/ming-storage-plan", "--focus", str(local)],
                                           Gio.SubprocessFlags.NONE)
                        return
                self.navigate(row.location_uri)
                return
            volume = getattr(row, "volume_object", None)
            if volume:
                device = volume.get_identifier("unix-device")
                if device:
                    if Path("/usr/local/bin/ming-storage-plan").is_file():
                        Gio.Subprocess.new(["/usr/local/bin/ming-storage-plan", "--focus", device],
                                           Gio.SubprocessFlags.NONE)
                    else:
                        self.toast("磁盘管理组件不可用，未请求挂载。")
                    return
                operation = Gtk.MountOperation(parent=self)

                def mounted(source, result):
                    try:
                        source.mount_finish(result)
                        mount = source.get_mount()
                        if mount:
                            self.navigate(mount.get_root().get_uri())
                    except GLib.Error as error:
                        self.toast(str(error))

                volume.mount(0, operation, None, mounted)

        def _show_mount_menu(self, row, button):
            popover = Gtk.Popover()
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            box.set_margin_top(8)
            box.set_margin_bottom(8)
            box.set_margin_start(8)
            box.set_margin_end(8)
            unmount = Gtk.Button(label="卸载")
            unmount.connect("clicked", lambda _button: self._unmount(row.mount_object))
            if row.mount_object.can_unmount():
                box.append(unmount)
            if row.mount_object.can_eject():
                eject = Gtk.Button(label="弹出")
                eject.connect("clicked", lambda _button: self._eject(row.mount_object))
                box.append(eject)
            popover.set_child(box)
            popover.set_parent(button)
            popover.connect("closed", lambda obj: obj.unparent())
            popover.popup()

        def _unmount(self, mount):
            operation = Gtk.MountOperation(parent=self)
            mount.unmount_with_operation(
                Gio.MountUnmountFlags.NONE,
                operation,
                None,
                lambda source, result: self._finish_mount_action(
                    source, result, "unmount_with_operation_finish"
                ),
            )

        def _eject(self, mount):
            operation = Gtk.MountOperation(parent=self)
            # Capture the entire physical device identity before Gio changes it.
            proof = None
            try:
                module = _sound_feedback_module()
                if module is not None:
                    proof = module.capture_eject(mount)
            except Exception:
                pass
            mount.eject_with_operation(
                Gio.MountUnmountFlags.NONE,
                operation,
                None,
                lambda source, result: self._finish_mount_action(
                    source, result, "eject_with_operation_finish", proof
                ),
            )

        def _confirm_ejected(self, proof):
            try:
                if not self._watchers_stopped and proof.confirmed(self.volume_monitor):
                    _optional_feedback("storage-ejected")
            except Exception:
                pass
            return False

        def _finish_mount_action(self, source, result, finish_method, proof=None):
            try:
                done = getattr(source, finish_method)(result)
                self.navigate(self.model.home_uri)
                # Never equate a single successful unmount or a spontaneous
                # disconnect with a complete, verified physical-drive eject.
                if done is True and finish_method == "eject_with_operation_finish" and proof is not None:
                    GLib.timeout_add(350, self._confirm_ejected, proof)
            except GLib.Error as error:
                self.toast(str(error))

        def _on_key_pressed(self, _controller, keyval, _keycode, state):
            shortcuts = Gdk.ModifierType.CONTROL_MASK
            modifiers = state & (shortcuts | Gdk.ModifierType.SHIFT_MASK |
                                 Gdk.ModifierType.ALT_MASK | Gdk.ModifierType.SUPER_MASK)
            if not modifiers and keyval == Gdk.KEY_F5:
                self.refresh_sidebar()
                self.reload()
            elif modifiers == shortcuts and keyval == Gdk.KEY_f:
                self.search.grab_focus()
            elif modifiers == shortcuts and keyval == Gdk.KEY_l:
                self._show_location_dialog()
            elif modifiers == Gdk.ModifierType.ALT_MASK:
                direction = {Gdk.KEY_Left: "back", Gdk.KEY_Right: "forward",
                             Gdk.KEY_Up: "up"}.get(keyval)
                if not direction:
                    return False
                if getattr(self, direction + "_button").get_sensitive():
                    self.go_history(direction)
            else:
                return False
            return True

        def _show_location_dialog(self):
            dialog = Gtk.Dialog(title="前往位置", transient_for=self, modal=True)
            dialog.add_button("取消", Gtk.ResponseType.CANCEL)
            dialog.add_button("前往", Gtk.ResponseType.OK)
            entry = Gtk.Entry(placeholder_text="输入绝对路径或位置地址", activates_default=True)
            entry.update_property([Gtk.AccessibleProperty.LABEL], ["文件夹路径或地址"])
            for side in ("top", "bottom", "start", "end"):
                getattr(entry, "set_margin_" + side)(18)
            dialog.get_content_area().append(_dialog_input(entry))
            dialog.set_default_response(Gtk.ResponseType.OK)
            dialog.set_response_sensitive(Gtk.ResponseType.OK, False)
            entry.connect("changed", lambda box: dialog.set_response_sensitive(
                Gtk.ResponseType.OK, bool(box.get_text().strip())))

            def response(_dialog, response_id):
                if response_id == Gtk.ResponseType.OK:
                    location = os.path.expanduser(entry.get_text().strip())
                    if location.startswith("/"):
                        self.navigate(Gio.File.new_for_path(location).get_uri())
                    elif GLib.uri_peek_scheme(location):
                        self.navigate(Gio.File.new_for_uri(location).get_uri())
                    else:
                        self.toast("请输入绝对路径或有效的位置地址。")
                dialog.destroy()

            dialog.connect("response", response)
            dialog.present()
            entry.grab_focus()

        def navigate(self, uri):
            self._run_query(self.model.prepare_navigate(uri))

        def go_history(self, direction):
            self._run_query(getattr(self.model, "prepare_" + direction)())

        def reload(self, uri=None):
            query = (self.model.prepare_search(self.active_search) if self.active_search and uri is None
                     else self.model.prepare_load(uri))
            self._run_query(query)

        def _run_query(self, query):
            if self.query_token:
                self.query_token.cancel()
            self.query_token = CancellationToken()
            token = self.query_token
            self.query_generation += 1
            generation = self.query_generation
            self.pending_query = True
            self.loading.set_visible(True)
            self.loading.start()
            self.pending_search = bool(query.search_text)
            same_location = query.uri == self.model.current_uri and self.has_location
            focus = self.get_focus()
            if not same_location and focus and (focus is self.search or focus.is_ancestor(self.search)):
                self.location_button.grab_focus()
            self.search.set_sensitive(same_location)
            self.view_stack.set_sensitive(same_location)
            self.empty_action.set_sensitive(False)
            self.summary_detail.set_text("正在搜索…" if query.search_text else "正在读取…")

            def worker():
                try:
                    if DISKS and self._disk_guards:
                        DISKS.guard_location(STORAGE.local_path(query.uri), self._disk_guards)
                    result = self.model.execute_query(query, token)
                    error = None
                except Exception as caught:
                    result = None
                    error = caught
                # 慢速软件渲染下旋转指示器可能持续占用空闲周期。只提高完成通知优先级。
                GLib.idle_add(self._finish_query, generation, token, result, error,
                              priority=GLib.PRIORITY_DEFAULT)

            threading.Thread(target=worker, daemon=True).start()

        def _finish_query(self, generation, token, result, error):
            if generation != self.query_generation or token.cancelled:
                return False
            self.pending_query = False
            self.loading.stop()
            self.loading.set_visible(False)
            self.pending_search = False
            self.empty_action.set_sensitive(True)
            self.search.set_sensitive(self.has_location or not error)
            self.view_stack.set_sensitive(True)
            if error:
                self._sync_sidebar_selection()
                if self.has_location:
                    self._refresh_summary()
                else:
                    self.summary_detail.set_text("未能读取")
                    self._show_empty_state("unavailable")
                # A network GFile URI could include credentials; do not echo it.
                self.toast("无法读取此位置。请检查连接、路径或访问权限。")
                self._reload_changed_volumes()
                return False
            selection = self.selection.get_selected_item() if (
                result.query.uri == self.model.current_uri and result.query.search_text == self.active_search
                and result.query.uri in STORAGE.TITLES) else None
            items = self.model.commit_query(result)
            self.has_location = True
            self.active_search = result.query.search_text
            if not self.active_search and self.search.get_text():
                self.search.set_text("")
            self._render_items(items)
            if selection and not self.on_home:
                for index, item in enumerate(items):
                    if item.uri == selection.item.uri:
                        self.selection.set_selected(index)
                        break
            self._render_breadcrumbs()
            self._sync_sidebar_selection()
            self.back_button.set_sensitive(bool(self.model._back))
            self.forward_button.set_sensitive(bool(self.model._forward))
            self.up_button.set_sensitive(bool(self.model.parent()))
            self._reload_changed_volumes()
            return False

        def _folder_label(self, path):
            roots = self.model.snapshot.inventory.roots
            for index, root in enumerate(roots, 1):
                if root.path in path.parents:
                    directory = "我的存储" if root.path == path.parent else str(path.parent.relative_to(root.path))
                    directory = next((LOCATION_NAMES[key] for key, place in self.special.items()
                                      if path.parent == place), directory)
                    if len(roots) > 1:
                        return "空间 %d · %s" % (index, directory)
                    return directory
            return path.parent.name

        def _render_storage(self, items):
            snapshot = self.model.snapshot
            page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                           margin_start=30, margin_end=30, margin_top=7, margin_bottom=10)
            self.home_page.set_child(page)
            heading = Gtk.Box(spacing=8)
            heading.append(Gtk.Label(label="我的存储", xalign=0, hexpand=True, css_classes=["title-1"]))
            create = Gtk.Button(css_classes=["suggested-action", "storage-create"])
            create.set_child(Adw.ButtonContent(icon_name="folder-new-symbolic", label="新建文件夹"))
            create.connect("clicked", lambda *_: self._new_folder_dialog())
            heading.append(create)
            page.append(heading)
            if snapshot.interrupted and not self.operation_token:
                notice = Adw.Banner(title="上次复制可能中断，请检查保存位置。",
                                    button_label="查看记录", revealed=True)
                notice.connect("button-clicked", lambda *_: self._last_copy())
                page.append(notice)
            page.append(self._space_card(snapshot))

            tiles = Gtk.FlowBox(homogeneous=True, selection_mode=Gtk.SelectionMode.NONE,
                                min_children_per_line=2, max_children_per_line=7)
            self.category_buttons = {}
            for key, label, icon, color in CATEGORIES:
                face = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7, halign=Gtk.Align.CENTER)
                image = Gtk.Image(icon_name=icon, pixel_size=24, halign=Gtk.Align.CENTER,
                                  css_classes=["storage-tile", color])
                face.append(image)
                face.append(Gtk.Label(label=label))
                tile = Gtk.Button(child=face, css_classes=["flat", "storage-shortcut"])
                uri = self.special["Downloads"].as_uri() if key == "downloads" else "ming:///" + key
                tile.connect("clicked", lambda _, target=uri: self.navigate(target))
                tiles.append(tile)
                self.category_buttons[key] = tile
            page.append(tiles)
            recent = Gtk.Box()
            title = "最近修改" if items and snapshot.modified_fallback else "最近使用"
            recent.append(Gtk.Label(label=title, xalign=0, hexpand=True, css_classes=["title-3"]))
            see_all = self._storage_link("查看全部")
            see_all.connect("clicked", lambda *_: self.navigate(STORAGE.RECENT))
            recent.append(see_all)
            recent_section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
            recent_section.append(recent)
            page.append(recent_section)
            if not items:
                empty = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10,
                                margin_top=16, css_classes=["empty-recent"])
                empty.append(Gtk.Image(icon_name="document-open-recent-symbolic", pixel_size=30))
                empty.append(Gtk.Label(label="暂无最近文件"))
                page.append(empty)
                return
            grid = Gtk.Grid(column_spacing=12, row_spacing=2, css_classes=["storage-table"])
            recent_section.append(grid)
            for x, text in enumerate(("名称", "所在文件夹", "修改时间", "大小")):
                grid.attach(Gtk.Label(label=text, xalign=0, ellipsize=3, css_classes=["metadata"]),
                            x, 0, 1, 1)
            for index, item in enumerate(items):
                y = index * 2 + 2
                grid.attach(Gtk.Separator(), 0, y - 1, 5, 1)
                path = STORAGE.local_path(item.uri)
                kind = STORAGE.category(path)
                badge, color = next(((icon, color) for key, _, icon, color in CATEGORIES if key == kind),
                                    ("text-x-generic-symbolic", "blue"))
                row = Gtk.Box(spacing=10)
                row.append(Gtk.Image(icon_name=badge, pixel_size=18,
                                     css_classes=["storage-file", color]))
                row.append(Gtk.Label(label=item.display_name, xalign=0, ellipsize=3, hexpand=True))
                open_file = Gtk.Button(child=row, hexpand=True, css_classes=["flat", "storage-row"])
                open_file.file_object = FileObject(item)
                open_file.set_tooltip_text(item.display_name)
                self._attach_context_gestures(open_file)
                open_file.connect("clicked", lambda _, entry=item: self.open_item(entry))
                grid.attach(open_file, 0, y, 1, 1)
                folder = self._folder_label(path)
                try:
                    modified = datetime.fromtimestamp(item.modified)
                    date = ("今天 " + modified.strftime("%H:%M") if modified.date() == datetime.now().date()
                            else modified.strftime("%Y-%m-%d"))
                except (OSError, OverflowError, ValueError):
                    date = "—"
                for x, value in enumerate((folder, date, GLib.format_size(item.size)), 1):
                    field = Gtk.Label(label=value, xalign=0, max_width_chars=12, ellipsize=3,
                                      css_classes=["metadata"])
                    field.set_tooltip_text(value)
                    grid.attach(field, x, y, 1, 1)
                menu = self._icon_button("view-more-symbolic", "更多操作")
                menu.file_object = open_file.file_object
                menu.connect("clicked", lambda button: self._show_item_menu(button, 10, 20))
                grid.attach(menu, 4, y, 1, 1)

        @staticmethod
        def _storage_link(title):
            row = Gtk.Box(spacing=7)
            row.append(Gtk.Label(label=title))
            row.append(Gtk.Image(icon_name="go-next-symbolic", pixel_size=14))
            return Gtk.Button(child=row, css_classes=["flat", "storage-link"])

        def _space_card(self, snapshot):
            inventory = snapshot.inventory
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                           css_classes=["storage-card"])
            line = Gtk.Box(spacing=8)
            card.append(line)
            total = inventory.total
            used = total - inventory.available
            warnings = []
            if total:
                line.append(Gtk.Label(label=GLib.format_size(used), css_classes=["title-2"]))
                line.append(Gtk.Label(label="已用，共 " + GLib.format_size(total), xalign=0,
                                      hexpand=True, wrap=True))
            elif inventory.roots:
                line.append(Gtk.Label(label="主文件夹可用 " + GLib.format_size(inventory.roots[0].available),
                                      xalign=0, hexpand=True, wrap=True, css_classes=["title-3"]))
                warnings.append("未识别到独立的内置数据空间。系统和外接设备容量未计入。")
            else:
                line.append(Gtk.Label(label="暂时无法读取存储空间", xalign=0, hexpand=True, wrap=True))
            manage = self._storage_link("管理空间")
            manage.connect("clicked", lambda *_: self._manage_space(snapshot))
            line.append(manage)
            if total:
                legend = Gtk.Box(spacing=12)
                pos, stops = 0, []
                for kind, label, color in (("videos", "视频", "#008567"), ("pictures", "图片", "#4a9cea"),
                                           ("packages", "安装包", "#9981df"), ("documents", "文档", "#e7a128"),
                                           ("other", "其他", "#88a19b")):
                    end = used if kind == "other" else min(used, pos + snapshot.usage.get(kind, 0))
                    if end > pos:
                        stops.extend(("%s %.5f%%" % (color, pos * 100 / total),
                                      "%s %.5f%%" % (color, end * 100 / total)))
                    item = Gtk.Label()
                    item.set_markup('<span foreground="%s">●</span> %s' % (color, label))
                    item.set_tooltip_text(GLib.format_size(end - pos))
                    legend.append(item)
                    pos = end
                stops.extend(("#cdded8 %.5f%%" % (used * 100 / total), "#cdded8 100%"))
                bar = Gtk.Box(height_request=11, css_classes=["usage-bar"])
                style = Gtk.CssProvider()
                style.load_from_string(".usage-bar { border-radius: 8px; background-image: "
                                       "linear-gradient(to right, " + ", ".join(stops) + "); }")
                bar.get_style_context().add_provider(style, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
                card.append(bar)
                legend.append(Gtk.Label(label="可用 " + GLib.format_size(inventory.available),
                                        xalign=1, hexpand=True, ellipsize=3))
                card.append(legend)
            if inventory.offline:
                warnings.append("%d 个空间离线或不可写，已暂停自动分配。" % inventory.offline)
            if inventory.invalid:
                warnings.append("存储配置无法读取，已暂停自动分配。")
            if snapshot.partial:
                warnings.append("仅显示部分文件，未统计的占用归入其他。")
            if warnings:
                card.append(Gtk.Label(label=" ".join(warnings), wrap=True, xalign=0, css_classes=["caption"]))
            return card

        def _manage_space(self, snapshot):
            inv = snapshot.inventory
            text = ["手动选择“复制到我的存储”时，小文件优先使用固态盘，512 MiB 及以上优先选择剩余空间充足的磁盘。每个空间保留 5% 和 256 MiB 中较大者。"]
            for root in inv.eligible:
                text.append("%s  ·  %s  ·  可分配 %s" % (root.path.name, "SSD" if root.fast else "HDD",
                                                         GLib.format_size(root.budget)))
            if not inv.eligible:
                text.append("当前没有可自动分配的空间，可使用主文件夹。")
            if inv.offline or inv.invalid:
                text.append("存在离线空间或配置异常，自动分配已暂停。")
            manager = Path("/usr/local/bin/ming-storage-plan").is_file()
            if manager:
                text.append("应用自动保存需另行授权。可按用途查看实际目录、设置首选盘或关闭分配。")
            dialog = Adw.MessageDialog(transient_for=self, heading="管理空间", body="\n\n".join(text))
            dialog.add_response("close", "关闭")
            if manager:
                dialog.add_response("policy", "自动保存")
            dialog.add_response("large", "大文件")
            dialog.add_response("join", "加入文件夹")
            dialog.set_response_enabled("join", not inv.invalid and not inv.offline)
            if inv.personal:
                dialog.add_response("remove", "移除空间")
            dialog.set_close_response("close")

            def selected(_dialog, key):
                if key == "policy":
                    Gio.Subprocess.new(["/usr/local/bin/ming-storage-plan"], Gio.SubprocessFlags.NONE)
                elif key == "large":
                    self.navigate(STORAGE.LARGE)
                elif key == "join":
                    self._choose_storage()
                elif key == "remove":
                    self._choose_remove(inv.personal)
            dialog.connect("response", selected)
            dialog.present()

        def _choose_storage(self):
            chooser = Gtk.FileChooserNative(
                title="选择内置数据盘根目录中仅自己可访问的文件夹（ext4 / XFS）",
                transient_for=self, action=Gtk.FileChooserAction.SELECT_FOLDER,
                accept_label="选择", cancel_label="取消")

            def selected(dialog, response):
                file = dialog.get_file() if response == Gtk.ResponseType.ACCEPT else None
                dialog.destroy()
                if not file:
                    return
                if not file.get_path():
                    self.toast("请选择本地内置数据盘上的文件夹。")
                    return
                path = Path(file.get_path())
                self._confirm_storage("加入我的存储", str(path) +
                    "\n\n此文件夹会加入搜索和手动复制。应用自动保存需另行授权，不会移动已有文件或修改分区。"
                    "外接设备、系统盘和只读空间不支持加入。",
                    lambda: STORAGE.join_folder(Path.home(), path))

            chooser.connect("response", selected)
            chooser.show()

        def _choose_remove(self, personal):
            dialog = Adw.MessageDialog(transient_for=self, heading="选择要移除的空间",
                                       body="停止在我的存储中使用该目录，撤销自动保存授权，保留所有文件。")
            choices = Gtk.DropDown.new_from_strings(
                [name + "  ·  " + uuid[-8:] for uuid, name in personal])
            dialog.set_extra_child(choices)
            dialog.add_response("cancel", "取消")
            dialog.add_response("remove", "移除")
            dialog.set_close_response("cancel")
            dialog.set_default_response("cancel")

            def response(_dialog, key):
                index = choices.get_selected()
                if key == "remove" and index < len(personal):
                    def remove():
                        helper = Path("/usr/local/lib/ming-os/ming_storage_routes.py")
                        if helper.is_file():
                            _load_module(helper.name).leave(Path.home(), *personal[index])
                        else:
                            STORAGE.leave_folder(Path.home(), *personal[index])
                    self._change_storage(remove)
            dialog.connect("response", response)
            dialog.present()

        def _confirm_storage(self, title, message, operation):
            dialog = Adw.MessageDialog(transient_for=self, heading=title, body=message)
            dialog.add_response("cancel", "取消")
            dialog.add_response("join", "确认加入")
            dialog.set_close_response("cancel")
            dialog.set_default_response("cancel")
            dialog.connect("response", lambda _, key: self._change_storage(operation) if key == "join" else None)
            dialog.present()

        def _change_storage(self, operation):
            def done(message):
                self.toast(message)
                self.reload()
                return False

            def worker():
                try:
                    operation()
                    message = "已更新我的存储，原文件保留在原处。"
                except (ValueError, OSError, RuntimeError) as exc:
                    message = str(exc)
                GLib.idle_add(done, message)
            threading.Thread(target=worker, daemon=True).start()

        def _refresh_summary(self):
            location = self.model.breadcrumbs()
            label = location[-1].label if location else "当前位置"
            if self.model.current_uri == MODEL.TRASH_URI:
                label = "回收站"
            elif self.model.current_uri == self.model.home_uri:
                label = "我的存储"
            elif (self.model.current_uri == STORAGE.RECENT and self.model.snapshot
                  and self.model.snapshot.modified_fallback):
                label = "最近修改"
            self.summary.set_text("搜索结果" if self.active_search else label)
            count = self.store.get_n_items()
            details = ("%d 个匹配项 · %s" % (count, label) if self.active_search else "%d 个项目" % count)
            if self.model.current_uri in STORAGE.TITLES and self.model.snapshot:
                if self.model.snapshot.partial:
                    details += " · 仅显示部分结果"
                if self.model.snapshot.inventory.offline:
                    details += " · 有空间离线"
            self.summary_detail.set_text(details)
            self.summary_detail.set_tooltip_text(details)
            self.summary_detail.set_max_width_chars(36)
            self.clear_button.set_visible(bool(self.active_search))

        def _show_empty_state(self, kind):
            icon, title, description, button = {
                "loading": ("folder-symbolic", "正在读取位置", "文件将在读取完成后显示。", ""),
                "unavailable": ("dialog-warning-symbolic", "无法读取此位置", "检查位置是否可用，或从侧栏选择其他位置。", "前往位置…"),
                "search": ("system-search-symbolic", "没有匹配的文件", "试试更短的文件名，或清除搜索返回文件夹。", "清除搜索"),
                "trash": ("user-trash-symbolic", "回收站是空的", "移到回收站的项目会显示在这里。", ""),
                "collection": ("folder-symbolic", "暂无项目", "这里会显示符合条件的文件。", ""),
                "starred": ("starred-symbolic", "还没有收藏", "右键点击我的存储中的项目，选择“收藏”。", ""),
                "folder": ("folder-symbolic", "这个文件夹是空的", "在这里新建文件夹，或将文件移到这里。", "新建文件夹"),
            }[kind]
            self.empty_kind = kind
            self.empty_state.set_icon_name(icon)
            self.empty_state.set_title(title)
            self.empty_state.set_description(description)
            self.empty_action.set_label(button)
            self.empty_action.set_visible(bool(button))
            self.empty_state.set_visible(True)
            self.view_stack.set_visible(False)

        def _use_empty_action(self):
            if self.pending_query:
                return
            if self.empty_kind == "search":
                self._clear_search()
            elif self.empty_kind == "folder":
                self._new_folder_dialog()
            elif self.empty_kind == "unavailable":
                self._show_location_dialog()

        def _render_items(self, items):
            self.store.remove_all()
            uri = self.model.current_uri
            self.on_home = uri == STORAGE.HOME and not self.active_search
            self.home_page.set_visible(self.on_home)
            for widget in (self.summary_bar, self.location_bar, self.up_button, self.list_toggle, self.grid_toggle):
                widget.set_visible(not self.on_home)
            self.search.props.placeholder_text = ("搜索我的存储" if uri in (STORAGE.HOME, STORAGE.ALL)
                                                  else "搜索文件名，按回车")
            writable = self._write_uri() is not None
            self.new_folder_button.set_sensitive(writable)
            self.paste_button.set_sensitive(writable and bool(self.clipboard_uri))
            self.empty_button.set_visible(uri == MODEL.TRASH_URI)
            if self.on_home:
                self.view_stack.set_visible(False)
                self.empty_state.set_visible(False)
                self._render_storage(items)
                return
            self.store.splice(0, 0, [FileObject(item) for item in items])
            self._refresh_summary()
            if not items:
                kind = ("search" if self.active_search else "trash" if self.model.current_uri == MODEL.TRASH_URI
                        else "starred" if uri == STORAGE.STARRED else "collection"
                        if uri in STORAGE.TITLES and uri != STORAGE.ALL else "folder")
                self._show_empty_state(kind)
            else:
                self.empty_state.set_visible(False)
                self.view_stack.set_visible(True)

        def _render_breadcrumbs(self):
            child = self.crumb_box.get_first_child()
            while child is not None:
                self.crumb_box.remove(child)
                child = self.crumb_box.get_first_child()
            crumbs = self.model.breadcrumbs()
            for index, crumb in enumerate(crumbs):
                if index:
                    self.crumb_box.append(
                        Gtk.Image.new_from_icon_name("go-next-symbolic")
                    )
                last = index == len(crumbs) - 1
                label = Gtk.Label(label=crumb.label, ellipsize=3, max_width_chars=20)
                button = Gtk.Button(child=label)
                button.update_property([Gtk.AccessibleProperty.LABEL], [crumb.label])
                button.set_tooltip_text(crumb.label)
                button.add_css_class("flat")
                if last:
                    button.add_css_class("ming-current-crumb")
                button.connect(
                    "clicked", lambda _button, uri=crumb.uri: self.navigate(uri)
                )
                self.crumb_box.append(button)

        def _on_search_text_changed(self, entry, _property):
            if not entry.get_text() and (self.pending_search or self.active_search and not self.pending_query):
                self._clear_search()

        def _clear_search(self):
            active = bool(self.pending_search or self.active_search and not self.pending_query)
            if active:
                self._run_query(self.model.prepare_load())
            self.search.set_text("")

        def _begin_search(self, query):
            if self.has_location and self.search.get_sensitive():
                if query.strip():
                    self._run_query(self.model.prepare_search(query))
                elif self.active_search:
                    self._clear_search()

        def _on_hidden_toggled(self, check):
            self.model.show_hidden = check.get_active()
            self.reload()

        def _on_sort_changed(self, *_args):
            keys = list(MODEL.SortKey)
            selected = min(self.sort_dropdown.get_selected(), len(keys) - 1)
            items = self.model.set_sort(
                keys[selected], self.descending_check.get_active()
            )
            if not self.on_home:
                self._render_items(items)

        def set_view(self, mode):
            self.view_stack.set_visible_child_name(mode)

        def _on_item_activated(self, _view, position):
            file_object = self.store.get_item(position)
            if file_object:
                self.open_item(file_object.item)

        def open_item(self, item):
            if not self._live_location(item.uri):
                return
            if item.is_directory:
                self.navigate(item.uri)
                return
            try:
                path = STORAGE.local_path(item.uri)
                if (path and path.suffix.lower() in
                        (".deb", ".rpm", ".appimage", ".flatpak", ".flatpakref", ".snap", ".exe", ".msi")):
                    # The extension chooses the inspector. It never authorizes
                    # installation or execution of the selected item.
                    Gio.Subprocess.new(["/usr/local/bin/ming-open-package", str(path)],
                                       Gio.SubprocessFlags.NONE)
                else:
                    Gio.AppInfo.launch_default_for_uri(item.uri, None)
            except GLib.Error as error:
                self.toast("无法打开：%s" % error)

        def _show_item_menu(self, widget, x, y):
            file_object = getattr(widget, "file_object", None)
            if file_object is None:
                return
            item = file_object.item
            popover = Gtk.Popover()
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            box.set_margin_top(8)
            box.set_margin_bottom(8)
            box.set_margin_start(8)
            box.set_margin_end(8)
            actions = [("打开", lambda: self.open_item(item))]
            if not item.is_directory:
                actions.append(("打开方式…", lambda: self._open_with(item)))
                archive_path = STORAGE.local_path(item.uri)
                if archive_path and archive_path.name.lower().endswith((".zip", ".7z", ".tgz", ".tar", ".tar.gz",
                                                                        ".tar.xz", ".tar.zst", ".tar.bz2", ".rar")):
                    def inspect_archive():
                        try:
                            Gio.Subprocess.new(["/usr/local/bin/ming-open-package", str(archive_path)],
                                               Gio.SubprocessFlags.NONE)
                        except GLib.Error:
                            self.toast("无法检查压缩文件。")
                    actions.append(("检查包内软件…", inspect_archive))
            if self.model.current_uri != MODEL.TRASH_URI and item.uri.startswith("file:///"):
                if not item.is_directory:
                    actions.append(("复制到我的存储", lambda: self._preview_storage_copy(item.uri)))
                path = STORAGE.local_path(item.uri)
                if path and (self.model.current_uri in STORAGE.TITLES or Path.home() in path.parents):
                    starred = item.uri in STORAGE.read_stars(self.star_file)
                    actions.append(("取消收藏" if starred else "收藏", lambda: self._toggle_star(item)))
                if self.model.current_uri in STORAGE.TITLES:
                    actions.append(("打开所在文件夹", lambda: self.navigate(self.model.backend.parent(item.uri))))
            if self.model.current_uri == MODEL.TRASH_URI:
                actions.extend(
                    [
                        ("恢复", lambda: self.perform_operation("restore", item.uri)),
                        ("永久删除", lambda: self._confirm_permanent_delete(item)),
                    ]
                )
            else:
                actions.extend(
                    [
                        ("剪切", lambda: self._set_clipboard(item, True)),
                        ("复制", lambda: self._set_clipboard(item, False)),
                        ("复制到…", lambda: self._choose_destination("copy", item.uri)),
                        ("移动到…", lambda: self._choose_destination("move", item.uri)),
                        ("重命名", lambda: self._rename_dialog(item)),
                        ("移到回收站", lambda: self.perform_operation("trash", item.uri)),
                    ]
                )
            for label, callback in actions:
                button = Gtk.Button(label=label, height_request=44)
                button.connect("clicked", lambda _button, action=callback: (popover.popdown(), action()))
                box.append(button)
            # A small display must not clip the final menu actions.
            scroll = Gtk.ScrolledWindow()
            scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            scroll.set_max_content_height(max(160, min(490, self.get_height() - 100)))
            scroll.set_propagate_natural_height(True)
            scroll.set_child(box)
            popover.set_child(scroll)
            popover.set_parent(widget)
            popover.connect("closed", lambda obj: obj.unparent())
            rect = Gdk.Rectangle()
            rect.x, rect.y, rect.width, rect.height = int(x), int(y), 1, 1
            popover.set_pointing_to(rect)
            popover.popup()
            self.current_popover = popover

        def _storage_task(self, title, action, done, retry=None):
            if self.operation_token:
                self.toast("正在处理其他文件，请稍后再试或先取消。")
                return
            token = self.operation_token = CancellationToken()
            self.progress_label.set_label(title)
            self.progress.set_fraction(0)
            self.progress_revealer.set_reveal_child(True)

            def finish(result, error):
                if token is not self.operation_token:
                    return False
                self.operation_token = None
                self.progress_revealer.set_reveal_child(False)
                if not error:
                    done(result)
                elif isinstance(error, MODEL._OperationCancelled):
                    self.toast("操作已取消")
                else:
                    dialog = Adw.MessageDialog(transient_for=self, heading="请检查我的存储",
                                               body=storage_error_text(error))
                    dialog.add_response("close", "关闭")
                    dialog.set_close_response("close")
                    if isinstance(error, STORAGE.InvalidCopyRecord):
                        dialog.add_response("clear", "清除损坏记录")
                        dialog.connect("response", lambda _, key: self._clear_copy(error) if key == "clear" else None)
                    elif isinstance(error, STORAGE.CopyUncertain):
                        dialog.add_response("review", "查看记录")
                        dialog.connect("response", lambda _, key: self._last_copy() if key == "review" else None)
                        self.reload()
                    elif retry:
                        dialog.add_response("retry", "重新预览")
                        dialog.connect("response", lambda _, key: retry() if key == "retry" else None)
                    dialog.present()
                return False

            def progress(current, total):
                GLib.idle_add(self._set_progress, current, total)

            def worker():
                try:
                    token.raise_if_cancelled()
                    result = action(token, progress)
                except Exception as error:
                    GLib.idle_add(finish, None, error)
                else:
                    GLib.idle_add(finish, result, None)
            threading.Thread(target=worker, daemon=True).start()

        def _copy_dialog(self, title, message, source, target):
            dialog = Adw.MessageDialog(transient_for=self, heading=title, body=message)
            details = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
            for label, path in (("原文件", source), ("保存为", target)):
                details.append(Gtk.Label(label=label, xalign=0, css_classes=["dim-label", "caption"]))
                value = Gtk.Label(label=str(path), xalign=0, selectable=True, ellipsize=2,
                                  max_width_chars=42, hexpand=True)
                value.set_tooltip_text(str(path))
                details.append(value)
            dialog.set_extra_child(details)
            dialog.add_response("cancel", "取消")
            dialog.set_default_response("cancel")
            dialog.set_close_response("cancel")
            return dialog

        def _preview_storage_copy(self, uri, recover=None):
            def show(plan):
                conflict = plan.source.name != plan.name
                body = ("已有同名项目，将给副本改名，保留两份。" if conflict else "将创建副本，原文件保留在原处。")
                body += "\n%s  ·  %s  ·  可分配 %s" % (
                    GLib.format_size(plan.original[2]), "SSD" if plan.root.fast else "HDD",
                    GLib.format_size(plan.root.budget))
                dialog = self._copy_dialog("复制到我的存储", body, plan.source, plan.target)
                dialog.add_response("copy", "保留两份" if conflict else "确认复制")
                dialog.set_response_appearance("copy", Adw.ResponseAppearance.SUGGESTED)

                def response(_dialog, key):
                    if key == "copy":
                        self._storage_task(
                            "正在复制并校验文件",
                            lambda token, progress: STORAGE.commit_copy(
                                plan, self.model.data_dir, token, progress, recover),
                            self._copied_to_storage, lambda: self._preview_storage_copy(uri, recover))
                dialog.connect("response", response)
                dialog.present()

            self._storage_task("正在检查保存位置", lambda *_: STORAGE.preview_copy(uri), show,
                               lambda: self._preview_storage_copy(uri, recover))

        def _copied_to_storage(self, record):
            toast = Adw.Toast(title="已复制并校验，原文件保留在原处", button_label="撤销", timeout=7)
            toast.connect("button-clicked", lambda *_: self._undo_copy(record))
            self.toast_overlay.add_toast(toast)
            self.reload()

        def _last_copy(self):
            self._storage_task("正在读取复制记录",
                               lambda *_: STORAGE.read_copy_record(self.model.data_dir), self._show_copy_record)

        def _show_copy_record(self, record):
            if not record:
                self.toast("还没有复制到我的存储的记录。")
                return
            message = ("上次复制可能中断。请先查看保存位置。重新预览会从头复制，不会覆盖已有文件。"
                       if record.pending else "撤销会将未改动的副本移到回收站，保留原件。")
            dialog = self._copy_dialog("上次复制到我的存储", message + "\n清除记录不会删除文件。",
                                       record.source, record.target)
            dialog.add_response("clear", "清除记录")
            dialog.add_response("open", "查看位置")
            if record.pending:
                dialog.add_response("retry", "重新预览")
            else:
                dialog.add_response("undo", "撤销复制")

            def response(_dialog, key):
                if key == "open":
                    self._storage_task("正在检查保存位置", lambda *_: STORAGE.check_copy_location(record),
                                       lambda path: self.navigate(path.as_uri()))
                elif key == "clear":
                    self._clear_copy(record)
                elif key == "retry":
                    self._preview_storage_copy(record.source.as_uri(), record)
                elif key == "undo":
                    self._undo_copy(record)
            dialog.connect("response", response)
            dialog.present()

        def _clear_copy(self, record):
            self._storage_task("正在清除记录",
                               lambda *_: STORAGE.clear_copy_record(record, self.model.data_dir),
                               lambda _: self.reload())

        def _undo_copy(self, record):
            def undo(token, _progress):
                try:
                    STORAGE.undo_copy(record, self.model.data_dir, token, self.model.backend.trash)
                except GLib.Error as exc:
                    token.raise_if_cancelled()
                    raise ValueError("无法将副本移到回收站，请检查目标盘权限和回收站支持。") from exc

            def done(_result):
                self.toast("已撤销复制，副本已移到回收站。")
                self.reload()
            self._storage_task("正在核对原件和副本", undo, done)

        def _toggle_star(self, item):
            try:
                added = STORAGE.toggle_star(self.star_file, item.uri)
                self.toast("已收藏" if added else "已取消收藏")
                if self.model.current_uri == STORAGE.STARRED:
                    self.reload()
            except (OSError, ValueError):
                self.toast("无法更新收藏，请检查权限和收藏数量。")

        def _write_uri(self):
            uri = self.model.current_uri
            if uri in (STORAGE.HOME, STORAGE.ALL):
                return Path.home().as_uri()
            if uri in STORAGE.TITLES or uri == MODEL.TRASH_URI:
                return None
            local = STORAGE.local_path(uri)
            if local and any(point == local or point in local.parents for point in self._readonly_points):
                return None
            return uri

        def _show_background_menu(self, widget, x, y):
            """Show actions for the current directory rather than an item."""
            if not self.has_location or self.pending_query or not self._write_uri():
                return
            popover = Gtk.Popover()
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            box.set_margin_top(8)
            box.set_margin_bottom(8)
            box.set_margin_start(8)
            box.set_margin_end(8)
            actions = [
                ("新建空白文件", self._new_file_dialog),
                ("新建文件夹", self._new_folder_dialog),
            ]
            if STORAGE.local_path(self._write_uri()) is not None and OFFICE is not None:
                actions.extend((label, lambda kind=kind: self._new_office_file(kind))
                               for kind, label in OFFICE.available())
            if self.clipboard_uri:
                actions.append(("粘贴", self._paste_clipboard))
            actions.append(("刷新", self.reload))
            for label, callback in actions:
                button = Gtk.Button(label=label)
                button.connect(
                    "clicked",
                    lambda _button, action=callback: (popover.popdown(), action()),
                )
                box.append(button)
            popover.set_child(box)
            popover.set_parent(widget)
            popover.connect("closed", lambda obj: obj.unparent())
            popover.set_pointing_to(
                Gdk.Rectangle(x=int(x), y=int(y), width=1, height=1)
            )
            popover.popup()
            self.current_popover = popover

        def _open_with(self, item):
            file = Gio.File.new_for_uri(item.uri)
            dialog = Gtk.AppChooserDialog(
                transient_for=self,
                modal=True,
                file=file,
            )

            def response(chooser, response_id):
                if response_id == Gtk.ResponseType.OK:
                    app_info = chooser.get_app_info()
                    if app_info and self._live_location(item.uri):
                        try:
                            app_info.launch([file], None)
                        except GLib.Error as error:
                            self.toast("无法打开：%s" % error)
                chooser.destroy()

            dialog.connect("response", response)
            dialog.present()

        def _set_clipboard(self, item, cut):
            self.clipboard_uri = item.uri
            self.clipboard_cut = bool(cut)
            self.paste_button.set_sensitive(bool(self._write_uri()))
            self.toast("已剪切" if cut else "已复制")

        def _paste_clipboard(self):
            if not self.clipboard_uri:
                return
            if not self._write_uri():
                self.toast("请先进入文件夹")
                return
            operation = "move" if self.clipboard_cut else "copy"
            self.perform_operation(
                operation, self.clipboard_uri, self._write_uri()
            )

        def _new_folder_dialog(self):
            dialog = Gtk.Dialog(title="新建文件夹", transient_for=self, modal=True)
            dialog.add_button("取消", Gtk.ResponseType.CANCEL)
            dialog.add_button("创建", Gtk.ResponseType.OK)
            entry = Gtk.Entry(text="新建文件夹", activates_default=True)
            entry.set_margin_top(18)
            entry.set_margin_bottom(18)
            entry.set_margin_start(18)
            entry.set_margin_end(18)
            dialog.get_content_area().append(_dialog_input(entry))
            dialog.set_default_response(Gtk.ResponseType.OK)

            def response(_dialog, response_id):
                if response_id == Gtk.ResponseType.OK:
                    self.perform_operation(
                        "create_folder", self._write_uri(), entry.get_text()
                    )
                dialog.destroy()

            dialog.connect("response", response)
            dialog.present()

        def _new_office_file(self, kind):
            if not self._live_location(self._write_uri()):
                return
            directory = STORAGE.local_path(self._write_uri())
            if directory is None or OFFICE is None:
                self.toast("请选择本地文件夹，并确认系统办公模板已安装。")
                return

            def done(path):
                self.toast("已新建“%s”" % path.name)
                self.reload()

            self._storage_task("正在新建办公文件",
                               lambda token, _progress: OFFICE.create_blank(
                                   directory, kind, check=token.raise_if_cancelled), done)

        def _new_file_dialog(self):
            dialog = Gtk.Dialog(title="新建空白文件", transient_for=self, modal=True)
            dialog.add_button("取消", Gtk.ResponseType.CANCEL)
            dialog.add_button("创建", Gtk.ResponseType.OK)
            entry = Gtk.Entry(text="新建文件.txt", activates_default=True)
            entry.set_margin_top(18)
            entry.set_margin_bottom(18)
            entry.set_margin_start(18)
            entry.set_margin_end(18)
            dialog.get_content_area().append(_dialog_input(entry))
            dialog.set_default_response(Gtk.ResponseType.OK)

            def response(_dialog, response_id):
                if response_id == Gtk.ResponseType.OK:
                    self.perform_operation(
                        "create_file", self._write_uri(), entry.get_text()
                    )
                dialog.destroy()

            dialog.connect("response", response)
            dialog.present()

        def _confirm_empty_trash(self):
            dialog = Adw.MessageDialog(
                transient_for=self,
                heading="清空回收站？",
                body="其中的文件将被永久删除，此操作无法撤销。",
            )
            dialog.add_response("cancel", "取消")
            dialog.add_response("delete", "永久删除")
            dialog.set_default_response("cancel")
            dialog.set_close_response("cancel")
            dialog.set_response_appearance(
                "delete", Adw.ResponseAppearance.DESTRUCTIVE
            )
            dialog.connect(
                "response",
                lambda _dialog, response: self.perform_operation("empty_trash")
                if response == "delete"
                else None,
            )
            dialog.present()

        def _confirm_permanent_delete(self, item):
            dialog = Adw.MessageDialog(
                transient_for=self,
                heading="永久删除“%s”？" % item.display_name,
                body="此操作无法撤销。",
            )
            dialog.add_response("cancel", "取消")
            dialog.add_response("delete", "永久删除")
            dialog.set_default_response("cancel")
            dialog.set_close_response("cancel")
            dialog.set_response_appearance(
                "delete", Adw.ResponseAppearance.DESTRUCTIVE
            )
            dialog.connect(
                "response",
                lambda _dialog, response: self.perform_operation("delete", item.uri)
                if response == "delete"
                else None,
            )
            dialog.present()

        def _choose_destination(self, operation, source_uri):
            chooser = Gtk.FileChooserNative(
                title="选择目标文件夹",
                transient_for=self,
                action=Gtk.FileChooserAction.SELECT_FOLDER,
                accept_label="选择",
                cancel_label="取消",
            )

            def response(dialog, response_id):
                if response_id == Gtk.ResponseType.ACCEPT and dialog.get_file():
                    self.perform_operation(
                        operation, source_uri, dialog.get_file().get_uri()
                    )
                dialog.destroy()

            chooser.connect("response", response)
            chooser.show()

        def _rename_dialog(self, item):
            dialog = Gtk.Dialog(title="重命名", transient_for=self, modal=True)
            dialog.add_button("取消", Gtk.ResponseType.CANCEL)
            dialog.add_button("重命名", Gtk.ResponseType.OK)
            entry = Gtk.Entry(text=item.name, activates_default=True)
            entry.set_margin_top(18)
            entry.set_margin_bottom(18)
            entry.set_margin_start(18)
            entry.set_margin_end(18)
            dialog.get_content_area().append(_dialog_input(entry))
            dialog.set_default_response(Gtk.ResponseType.OK)

            def response(_dialog, response_id):
                if response_id == Gtk.ResponseType.OK:
                    self.perform_operation("rename", item.uri, entry.get_text())
                dialog.destroy()

            dialog.connect("response", response)
            dialog.present()

        def perform_operation(self, name, *args):
            if any(isinstance(arg, str) and arg.startswith("file:") and not self._live_location(arg)
                   for arg in args):
                return
            if self.operation_token:
                self.toast("正在处理其他文件，请稍后再试或先取消。")
                return
            token = CancellationToken()
            self.operation_token = token
            self.progress.set_fraction(0.0)
            self.progress.set_pulse_step(0.08)
            self.progress_label.set_label("正在处理文件")
            self.progress_revealer.set_reveal_child(True)

            def progress(current, total):
                GLib.idle_add(self._set_progress, current, total)

            def worker():
                method = getattr(self.model, name)
                kwargs = {"token": token}
                if name in {"copy", "copy_to_storage", "move", "empty_trash", "delete"}:
                    kwargs["progress"] = progress
                result = method(*args, **kwargs)
                GLib.idle_add(self._finish_operation, token, result)

            threading.Thread(target=worker, daemon=True).start()

        def _set_progress(self, current, total):
            if total:
                self.progress.set_fraction(min(1.0, current / total))
            else:
                self.progress.pulse()
            return False

        def _finish_operation(self, token, result):
            if token is not self.operation_token:
                return False
            self.operation_token = None
            self.progress_revealer.set_reveal_child(False)
            if result.success:
                if (
                    result.operation == "move"
                    and result.source_uri == self.clipboard_uri
                    and self.clipboard_cut
                ):
                    self.clipboard_uri = None
                    self.clipboard_cut = False
                    self.paste_button.set_sensitive(False)
                self.toast("操作完成")
                if not self.pending_query:
                    if self.on_home and result.operation == "create-folder":
                        self.navigate(STORAGE.ALL)
                    else:
                        self.reload()
            elif result.error.code != "cancelled":
                self.toast("操作失败：%s" % result.error.message)
            return False

        def _cancel_operation(self, _button):
            if self.operation_token:
                self.operation_token.cancel()
                self.progress_label.set_label("正在取消…")

        def toast(self, message):
            self.toast_overlay.add_toast(Adw.Toast(title=message, timeout=4))

        @staticmethod
        def _format_size(size):
            value = float(size)
            for unit in ("B", "KB", "MB", "GB", "TB"):
                if value < 1024 or unit == "TB":
                    return ("%.1f %s" % (value, unit)) if unit != "B" else ("%d B" % value)
                value /= 1024

    FILES_CSS = """
    window.ming-window-surface:not(.maximized):not(.fullscreen) { border-radius: 20px; }
    .ming-window-surface .ming-content headerbar,
    .ming-window-surface .ming-sidebar headerbar {
        padding: 9px 16px; border: none; box-shadow: none;
    }
    .ming-window-surface .ming-sidebar .navigation-sidebar { padding: 6px 12px; }
    .ming-window-surface .ming-sidebar .navigation-sidebar row { border-radius: 11px; }
    .ming-window-surface .ming-sidebar .trash-list { padding-bottom: 17px; }
    .ming-window-surface .ming-sidebar .side-section { font-size: 12px; }
    .ming-window-surface .search-field { min-height: 36px; }
    .ming-window-surface .search-key { font-size: 12px; margin: 0 12px 0 4px; }
    window.ming-window-surface .ming-location-bar {
        padding: 3px 8px 3px 0;
        border-bottom: 1px solid alpha(currentColor, .16);
    }
    window.ming-window-surface .ming-summary { padding: 8px 16px; min-height: 36px; }
    window.ming-window-surface .ming-file-view { border-top: 1px solid alpha(currentColor, .12); }
    window.ming-window-surface .ming-file-tile { padding: 10px; border-radius: 10px; }
    window.ming-window-surface .ming-progress {
        padding: 10px 14px;
        border-top: 1px solid alpha(currentColor, .16);
    }
    window.ming-window-surface.ming-sage .ming-sidebar {
        background: linear-gradient(145deg, #ecf6f2, #f0f4f2); color: #18382f; font-size: 14px;
    }
    window.ming-window-surface.ming-sage .ming-sidebar headerbar,
    window.ming-window-surface.ming-sage .ming-sidebar list { background-color: transparent; color: #18382f; }
    window.ming-window-surface.ming-sage .ming-location-bar,
    window.ming-window-surface.ming-sage .ming-summary { background-color: MING_ELEVATED; color: #18382f; }
    window.ming-window-surface.ming-sage .ming-current-crumb,
    window.ming-window-surface.ming-sage .ming-empty-action { background-color: #e8f2ec; color: #17664f; }
    window.ming-window-surface.ming-sage .ming-current-crumb:hover,
    window.ming-window-surface.ming-sage .ming-empty-action:hover { background-color: #d7ebe0; }
    window.ming-window-surface.ming-sage button:focus-visible,
    window.ming-window-surface.ming-sage .search-field:focus-within {
        outline: 2px solid #17664f;
        outline-offset: -2px;
    }
    .ming-sage .ming-content, .ming-sage .ming-content headerbar { background: white; color: #1e3836; }
    .ming-sage .side-section, .ming-sage .search-key, .ming-sage .empty-recent { color: #536e66; }
    .ming-sage .storage-table .metadata { color: #506b64; }
    .ming-sage windowcontrols button image { background: transparent; }
    .ming-sage .ming-sidebar row:selected { background: #cbeae0; color: #006852; font-weight: bold; }
    .ming-sage .ming-content .search-field { background: #eff5f3; border-radius: 12px; }
    .ming-sage .ming-content .search-field entry {
        background: transparent; border: none; box-shadow: none; outline: none; color: #193a33;
    }
    .ming-content .storage-card { padding: 16px 20px; border-radius: 17px; background: alpha(currentColor,.07); }
    .ming-sage .storage-card { background: linear-gradient(to right, #e3f3ed, #f2f8f6); }
    .ming-sage .storage-link { color: #006e56; }
    .ming-sage .storage-create { background: #087459; color: white; border-radius: 11px; padding: 8px 16px; }
    .ming-sage .storage-create:hover { background: #005d47; }
    .ming-content .storage-shortcut, .ming-content .storage-row { padding: 4px; font-weight: normal; }
    .ming-content .storage-tile { padding: 13px; border-radius: 16px; background: alpha(currentColor,.10); }
    .ming-content .storage-file { padding: 6px; border-radius: 8px; background: alpha(currentColor,.10); }
    .ming-sage .storage-tile.blue { color: #267fd6; }
    .ming-sage .storage-tile.purple { color: #8559cd; }
    .ming-sage .storage-tile.green { color: #008e76; }
    .ming-sage .storage-tile.orange { color: #d87715; }
    .ming-sage .storage-tile.pink { color: #de5076; }
    .ming-sage .storage-file { background: linear-gradient(#55acf8, #2565d9); color: white; }
    .ming-sage .storage-file.blue { background: linear-gradient(#ffb54d, #eb6364); }
    .ming-sage .storage-file.orange { background: linear-gradient(#ffba59, #e9852c); }
    .ming-sage .storage-file.purple, .ming-sage .storage-file.pink { background: linear-gradient(#fb87ae, #de4173); }
    window.ming-window-surface.ming-reduced-motion * {
        transition-duration: 0ms;
        animation-duration: 0ms;
    }
    window.ming-window-surface.ming-low-resource { box-shadow: none; }
    """.replace("MING_ELEVATED", MING_UI_TOKENS.get("surface_elevated", "#FBFDFB"))


    class MingFilesApplication(Adw.Application):
        def __init__(self, new_window=False):
            flags = Gio.ApplicationFlags.HANDLES_OPEN
            if new_window:
                flags |= Gio.ApplicationFlags.NON_UNIQUE
            super().__init__(application_id="org.mingos.Files", flags=flags)

        def do_startup(self):
            Adw.Application.do_startup(self)
            self._css_provider = Gtk.CssProvider()
            self._css_provider.load_from_string(FILES_CSS)
            display = Gdk.Display.get_default()
            if display:
                Gtk.StyleContext.add_provider_for_display(
                    display, self._css_provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
            self._style = Adw.StyleManager.get_default()
            self._style.connect("notify::dark", self._on_theme_changed)
            self._style.connect("notify::high-contrast", self._on_theme_changed)

        def _on_theme_changed(self, *_args):
            for window in self.get_windows():
                self._apply_theme(window)

        def _apply_theme(self, window):
            if self._style.get_dark() or self._style.get_high_contrast():
                window.remove_css_class("ming-sage")
            else:
                window.add_css_class("ming-sage")

        def do_activate(self):
            window = self.props.active_window
            if window is None:
                window = MingFiles(self)
            self._apply_theme(window)
            window.present()

        def do_open(self, files, _n_files, _hint):
            uri = files[0].get_uri() if files else None
            window = self.props.active_window
            if window is None:
                window = MingFiles(self, uri)
            elif uri:
                window.navigate(uri)
            self._apply_theme(window)
            window.present()

else:
    class MingFiles:
        """Import placeholder; main() reports the missing GTK/Gio runtime."""


def run_self_test(parent_path, backend):
    import shutil
    import tempfile

    parent = Path(parent_path).expanduser().resolve()
    if not parent.is_dir():
        raise ValueError("self-test parent must be an existing directory")
    root = Path(tempfile.mkdtemp(prefix="ming-files-self-test-", dir=parent))
    try:
        source = root / "source.txt"
        destination = root / "destination"
        source.write_text("ming-files-self-test\n", encoding="utf-8")
        destination.mkdir()
        copied_uri = backend.copy(source.as_uri(), destination.as_uri())
        renamed_uri = backend.rename(copied_uri, "renamed.txt")
        renamed = destination / "renamed.txt"
        if renamed.read_text(encoding="utf-8") != "ming-files-self-test\n":
            raise RuntimeError("copied file content mismatch")
        backend.delete(renamed_uri)
        backend.delete(source.as_uri())
        if renamed.exists() or source.exists():
            raise RuntimeError("Gio delete did not remove self-test files")
        return 0
    finally:
        shutil.rmtree(root, ignore_errors=True)


def build_parser():
    parser = argparse.ArgumentParser(description="Ming OS file manager")
    parser.add_argument("location", nargs="?", help="URI or local path to open")
    parser.add_argument("--new-window", action="store_true", help="open a separate window")
    parser.add_argument("--check-runtime", action="store_true", help="check GTK4 and Gio/GVfs")
    parser.add_argument("--self-test", metavar="DIR", help="exercise Gio copy, rename and delete in DIR")
    parser.add_argument("--version", action="store_true", help="show version")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.version:
        print("Ming Files %s" % VERSION)
        return 0
    if not GTK_AVAILABLE:
        print(
            "Ming Files requires GTK4, libadwaita and Gio/GVfs: %s" % GTK_IMPORT_ERROR,
            file=sys.stderr,
        )
        return 2
    try:
        backend = MODEL.GioFileBackend()
    except RuntimeError as error:
        print(str(error), file=sys.stderr)
        return 2
    if args.check_runtime:
        print("GTK4, libadwaita and Gio/GVfs are available")
        return 0
    if args.self_test:
        try:
            return run_self_test(args.self_test, backend)
        except Exception as error:
            print("Ming Files self-test failed: %s" % error, file=sys.stderr)
            return 1
    app = MingFilesApplication(args.new_window)
    run_argv = [sys.argv[0]]
    if args.location:
        run_argv.append(args.location)
    return app.run(run_argv)


if __name__ == "__main__":
    raise SystemExit(main())
