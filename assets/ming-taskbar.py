#!/usr/bin/env python3
"""Ming OS GTK3/X11 bottom taskbar.

The taskbar is deliberately a small user-session process.  It owns only its
window and launches existing Ming entry points; privileged device changes stay
behind the established settings/device-control backends.
"""

import argparse
import fcntl
import json
import os
import pathlib
import re
import signal
import subprocess
import threading
import time

import gi

gi.require_version('Gtk', '3.0')
gi.require_version('Gdk', '3.0')
gi.require_version('GdkX11', '3.0')
from gi.repository import Gdk, GdkX11, GLib, Gtk

try:
    gi.require_foreign("cairo")
    import cairo
except ImportError:
    cairo = None


APP_DIR = pathlib.Path("/usr/share/applications")
RUNTIME_DIR = pathlib.Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp"))
LOCK_PATH = RUNTIME_DIR / "ming-taskbar.lock"
READY_PATH = RUNTIME_DIR / "ming-taskbar.ready"
LOG_PATH = pathlib.Path.home() / ".cache" / "ming-os" / "ming-taskbar.log"
TASKBAR_WIDTH = 820
TASKBAR_HEIGHT = 56
TASKBAR_MARGIN = 10
REFRESH_MS = 1500
STATUS_REFRESH_MS = 8000
IMMERSIVE_REFRESH_MS = 500
BUTTON_SLOT = 40
CORNER_RADIUS = 18
MIN_MONITOR_MARGIN = 8
STARTUP_PROBE_MS = 700

FIXED_APPS = (
    ("应用库", "ming-app-library.desktop", "view-grid-symbolic", "ming-app-drawer --toggle"),
    ("设置", "ming-settings.desktop", "preferences-system-symbolic", "ming-control-center"),
    ("文件", "ming-files.desktop", "system-file-manager-symbolic", "ming-files"),
    ("Firefox", "ming-firefox.desktop", "web-browser-symbolic", "ming-firefox"),
    ("商店", "ming-store.desktop", "system-software-install-symbolic", "ming-store"),
    ("终端", "ming-terminal.desktop", "utilities-terminal-symbolic", "ming-terminal"),
)


def low_resource_mode():
    return any(os.environ.get(name, "0") == "1" for name in (
        "MING_TASKBAR_LOW_RESOURCE", "MING_LOW_RESOURCE", "MING_REDUCED_MOTION",
    ))


def log(message):
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a", encoding="utf-8") as stream:
            stream.write("[%s] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), message))
    except OSError:
        pass


def mark_ready():
    try:
        READY_PATH.parent.mkdir(parents=True, exist_ok=True)
        READY_PATH.write_text("%s\n" % os.getpid(), encoding="ascii")
    except OSError:
        pass


def clear_ready():
    try:
        if READY_PATH.read_text(encoding="ascii").strip() == str(os.getpid()):
            READY_PATH.unlink()
    except (OSError, ValueError):
        pass


def run_command(command, timeout=2):
    try:
        return subprocess.run(
            command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=timeout,
            check=False, env=os.environ.copy(),
        )
    except (OSError, subprocess.SubprocessError):
        return None


def run_json(command, timeout=3):
    result = run_command(command, timeout=timeout)
    if result is None or result.returncode != 0:
        return {}
    try:
        value = json.loads(result.stdout)
        return value if isinstance(value, dict) else {}
    except (TypeError, ValueError):
        return {}


def launch(command, *args):
    argv = list(command) if isinstance(command, (tuple, list)) else [command]
    argv.extend(args)
    try:
        child = subprocess.Popen(argv, start_new_session=True, close_fds=True)
        return child
    except OSError as exc:
        log("launch failed %r: %s" % (argv, exc))
        return None


def taskbar_width_for(width):
    screen_cap = max(1, width - 2 * MIN_MONITOR_MARGIN)
    return min(screen_cap, TASKBAR_WIDTH, max(620, int(width * 0.78)))


def layout_budget(width, app_count, window_count):
    """Capacity plan. Preserve clock, menu, quick settings and both overflow lists."""
    compact = width < 705
    show_search = width >= 305
    # CSS button width + box spacing, four controls (plus search where
    # available), clock and optional status text, with margin for theme fonts.
    reserved = (5 if show_search else 4) * BUTTON_SLOT + (88 if compact else 260)
    slots = max(0, (width - reserved) // BUTTON_SLOT)
    # On constrained screens keep essential pinned apps before inline windows;
    # every hidden launch / window remains reachable through the same buttons.
    app_slots = min(app_count, slots)
    return app_slots, min(window_count, max(0, slots - app_slots)), compact, show_search


def desktop_entry_path(name):
    path = APP_DIR / name
    return path if path.is_file() else None


def x11_window_id(window):
    try:
        return GdkX11.X11Window.get_xid(window)
    except (ImportError, AttributeError, TypeError):
        return None


def set_workarea_strut(window, screen_width, screen_height):
    """Reserve the bottom edge using the EWMH partial strut property."""
    xid = x11_window_id(window)
    if xid is None:
        return False
    bottom = TASKBAR_HEIGHT + TASKBAR_MARGIN * 2
    values = [0, 0, 0, bottom, 0, 0, 0, 0, 0, 0, 0, max(0, screen_width - 1)]
    result = run_command([
        "xprop", "-id", "0x%x" % xid, "-f", "_NET_WM_STRUT_PARTIAL", "32c",
        "-set", "_NET_WM_STRUT_PARTIAL", ",".join(str(value) for value in values),
    ])
    return bool(result and result.returncode == 0)


def clear_workarea_strut(window):
    xid = x11_window_id(window)
    if xid is None:
        return
    run_command(["xprop", "-id", "0x%x" % xid, "-remove", "_NET_WM_STRUT_PARTIAL"])


def monitor_geometry():
    screen = Gdk.Screen.get_default()
    if screen is None:
        return 0, 0, 1024, 768
    monitor = screen.get_primary_monitor()
    geometry = screen.get_monitor_geometry(monitor)
    return geometry.x, geometry.y, geometry.width, geometry.height


def window_rows():
    result = run_command(["wmctrl", "-lGx"], timeout=2)
    if result is None or result.returncode != 0:
        return []
    rows = []
    for line in result.stdout.splitlines():
        fields = line.split(None, 8)
        if len(fields) < 9 or not re.fullmatch(r"0x[0-9a-fA-F]+", fields[0]):
            continue
        window_id, desktop = fields[:2]
        wm_class, title = fields[6], fields[8]
        if not title or "ming-taskbar" in wm_class.lower():
            continue
        if any(token in wm_class.lower() for token in ("desktop", "plank", "xfce4-panel")):
            continue
        rows.append({"id": window_id, "desktop": desktop, "title": title, "class": wm_class})
    return rows


def active_window_id():
    root = run_command(["xprop", "-root", "_NET_ACTIVE_WINDOW"], timeout=1)
    if root is not None:
        active = re.search(r"0x[0-9a-fA-F]+", root.stdout)
        if active and int(active[0], 16):
            return active[0]
    return None


def active_fullscreen_window():
    """Return whether the active X11 client owns the fullscreen state."""
    active = active_window_id()
    if active is None:
        return False
    state = run_command(["xprop", "-id", active, "_NET_WM_STATE"], timeout=1)
    return bool(state and "_NET_WM_STATE_FULLSCREEN" in state.stdout)


def activate_window(window_id):
    result = run_command(["wmctrl", "-i", "-a", window_id], timeout=2)
    return bool(result and result.returncode == 0)


def window_icon_name(wm_class):
    name = (wm_class or "").lower()
    if "firefox" in name:
        return "web-browser-symbolic"
    if "terminal" in name:
        return "utilities-terminal-symbolic"
    if "thunar" in name or "file" in name:
        return "system-file-manager-symbolic"
    if "settings" in name:
        return "preferences-system-symbolic"
    return "application-x-executable-symbolic"


class SingleInstance:
    def __init__(self):
        self.handle = None

    def acquire(self):
        LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
        self.handle = LOCK_PATH.open("a+")
        try:
            fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, OSError):
            self.handle.close()
            self.handle = None
            return False
        self.handle.write("%s\n" % os.getpid())
        self.handle.flush()
        return True

    def close(self):
        if self.handle is not None:
            try:
                fcntl.flock(self.handle.fileno(), fcntl.LOCK_UN)
                self.handle.close()
            except OSError:
                pass
            self.handle = None


class MingTaskbar(Gtk.Window):
    def __init__(self):
        Gtk.Window.__init__(self, type=Gtk.WindowType.TOPLEVEL)
        self.low_resource = low_resource_mode()
        self._app_buttons = []
        self._window_buttons = []
        self._window_rows = None
        self._target_width = 0
        self._status_pending = False
        self._has_status = False
        self._keyboard_mode = False
        self._feedback = None
        self._menu = None
        self._previous_active = None
        self._destroyed = False
        self._shape_size = None
        self._status_labels = {}
        self._immersive = False
        self._build_window()
        self._build_ui()
        self._position_window()
        screen = self.get_screen()
        self._screen_handlers = [screen.connect("monitors-changed", self._on_monitors_changed),
                                 screen.connect("size-changed", self._on_monitors_changed)]
        self.connect("key-press-event", self._on_key_press)
        self.connect("focus-out-event", self._on_focus_out)
        self.connect("destroy", self._on_destroy)
        self._timers = [GLib.timeout_add(delay, fun) for delay, fun in (
            (REFRESH_MS, self.refresh_windows), (STATUS_REFRESH_MS, self.refresh_status),
            (IMMERSIVE_REFRESH_MS, self.refresh_immersive),
        )]

    def _build_window(self):
        self.set_title("Ming Taskbar")
        self.set_name("ming-taskbar")
        try:
            self.set_wmclass("ming-taskbar", "MingTaskbar")
        except (AttributeError, TypeError):
            pass
        self.set_decorated(False)
        self.set_resizable(False)
        self.set_type_hint(Gdk.WindowTypeHint.DOCK)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.set_keep_above(True)
        self.set_accept_focus(False)
        self.set_focus_on_map(False)
        # X11 sessions without a compositor expose the native window pixels
        # outside GTK's rounded CSS surface. Paint those pixels with the same
        # Ming Mint surface so the corner fallback is light instead of black.
        try:
            window_color = Gdk.RGBA()
            window_color.parse("#eef7f2" if self.low_resource else "#f5fbf7")
            self.override_background_color(Gtk.StateFlags.NORMAL, window_color)
        except (AttributeError, TypeError, ValueError):
            pass
        # Keep the native opaque window visual.  An app-paintable GTK window
        # can acquire an ARGB visual and become black on X11 sessions without
        # a compositor, even when its CSS surface is opaque.
        self.set_size_request(-1, TASKBAR_HEIGHT)
        self.connect("realize", self._on_realize)
        self.connect("size-allocate", self._shape_corners)
        provider = Gtk.CssProvider()
        provider.load_from_data(self._css().encode("utf-8"))
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )

    def _css(self):
        if self.low_resource:
            surface = "#eef7f2"
            shadow = "0 2px 8px rgba(24, 74, 65, 0.18)"
        else:
            # Keep the normal surface opaque as well.  VirtualBox/XRender
            # sessions may have no compositor, in which case a translucent
            # GTK surface renders as a black rectangle instead of glass.
            surface = "#f5fbf7"
            shadow = "0 5px 22px rgba(24, 74, 65, 0.22)"
        return """
        #ming-taskbar {{ background-color: {surface}; border: 1px solid rgba(47,138,125,0.42);
            border-radius: {radius}px; box-shadow: {shadow}; padding: 6px 10px; }}
        #ming-taskbar button {{ color: #17443d; background: transparent; border: 0; border-radius: 12px;
            padding: 5px 6px; min-width: 24px; min-height: 28px; }}
        #ming-taskbar button:hover, #ming-taskbar button:focus {{ background: rgba(47,138,125,0.16); }}
        #ming-taskbar button:focus {{ box-shadow: inset 0 0 0 2px #17664f; }}
        #ming-taskbar button.taskbar-starting, #ming-taskbar button.taskbar-window {{
            background: rgba(47,138,125,0.10);
        }}
        #ming-taskbar button.taskbar-starting {{ box-shadow: inset 0 -2px #17664f; }}
        #ming-taskbar button:checked {{ background: rgba(47,138,125,0.23); }}
        #ming-taskbar .taskbar-label {{ color: #17443d; font-size: 12px; }}
        #ming-taskbar .taskbar-status {{ color: #24584f; font-size: 11px; }}
        #ming-taskbar .taskbar-divider {{ color: rgba(47,138,125,0.44); }}
        """.format(surface=surface, shadow=shadow, radius=CORNER_RADIUS if cairo else 0)

    def _on_realize(self, _widget):
        _x, _y, width, height = monitor_geometry()
        set_workarea_strut(self.get_window(), width, height)
        self._shape_corners(self, self.get_allocation())

    def _shape_corners(self, _widget, allocation):
        """Clip the opaque native window once per size; no compositor required."""
        native = self.get_window()
        key = allocation.width, allocation.height
        if not cairo or native is None or key == self._shape_size:
            return
        width, height = key
        radius = min(CORNER_RADIUS, width // 2, height // 2)
        if radius < 1:
            return
        region = cairo.Region(cairo.RectangleInt(0, radius, width, height - 2 * radius))
        for row in range(radius):
            # Sample the rounded corner on either side of each scanline.
            extent = (radius ** 2 - (radius - row - 0.5) ** 2) ** 0.5
            inset = max(0, round(radius - extent))
            region.union(cairo.RectangleInt(inset, row, width - 2 * inset, 1))
            region.union(cairo.RectangleInt(inset, height - 1 - row, width - 2 * inset, 1))
        native.shape_combine_region(region, 0, 0)
        self._shape_size = key

    def _position_window(self):
        x, y, width, height = monitor_geometry()
        taskbar_width = taskbar_width_for(width)
        self._target_width = taskbar_width
        self._apply_layout()
        # Fixed-size GTK3 docks otherwise map at their child natural width;
        # the requested display width must also drive the geometry hint.
        self.set_size_request(taskbar_width, TASKBAR_HEIGHT)
        self.resize(taskbar_width, TASKBAR_HEIGHT)
        self.move(x + max(0, (width - taskbar_width) // 2), y + height - TASKBAR_HEIGHT - TASKBAR_MARGIN)

    def _on_monitors_changed(self, _screen):
        self._position_window()
        if not self._immersive and self.get_window() is not None:
            _x, _y, width, height = monitor_geometry()
            set_workarea_strut(self.get_window(), width, height)

    def _button(self, label, icon, callback, tooltip=None):
        button = Gtk.Button()
        button.set_relief(Gtk.ReliefStyle.NONE)
        button.set_valign(Gtk.Align.CENTER)
        button.set_tooltip_text(tooltip or label)
        button.get_accessible().set_name(tooltip or label)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        image = Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.BUTTON)
        box.pack_start(image, True, True, 0)
        if label:
            text = Gtk.Label(label=label)
            text.get_style_context().add_class("taskbar-label")
            box.pack_start(text, False, False, 0)
        button.add(box)
        button.connect("clicked", callback)
        return button

    def _build_ui(self):
        root = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.add(root)

        self.menu_button = self._button("", "ming-os-menu", self._show_menu, "Ming 菜单")
        if not Gtk.IconTheme.get_default().has_icon("ming-os-menu"):
            image = self.menu_button.get_child().get_children()[0]
            image.set_from_icon_name("open-menu-symbolic", Gtk.IconSize.BUTTON)
        root.pack_start(self.menu_button, False, False, 0)
        self.search_button = self._button("", "system-search-symbolic", self._open_drawer, "搜索应用")
        root.pack_start(self.search_button, False, False, 0)

        self.app_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        root.pack_start(self.app_box, False, False, 0)
        self.more_apps_button = self._button("", "view-more-symbolic", self._show_more_apps, "更多固定应用")
        root.pack_start(self.more_apps_button, False, False, 0)
        self.window_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        root.pack_start(self.window_box, False, False, 0)
        self.windows_button = self._button("", "view-list-symbolic", self._show_window_menu, "运行中的窗口")
        root.pack_start(self.windows_button, False, False, 0)

        self.status_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        root.pack_end(self.status_box, False, False, 0)
        self.quick_button = self._button("", "preferences-system-symbolic", self._show_quick_settings, "快速设置")
        self.status_box.pack_start(self.quick_button, False, False, 0)
        self._status_labels["network"] = self._status_label("网络")
        self._status_labels["audio"] = self._status_label("音量")
        self._status_labels["battery"] = self._status_label("电源")
        for label in self._status_labels.values():
            self.status_box.pack_start(label, False, False, 0)
        self.clock = Gtk.Label(label="--:--")
        self.clock.get_style_context().add_class("taskbar-status")
        self.status_box.pack_end(self.clock, False, False, 2)
        self.refresh_apps()
        self.refresh_windows()
        self.refresh_status()

    def _apply_layout(self):
        app_count, window_count, compact, show_search = layout_budget(
            self._target_width, len(self._app_buttons), len(self._window_buttons))
        self._app_inline_count = app_count
        for index, button in enumerate(self._app_buttons):
            self._adaptive_visibility(button, index < app_count)
        for index, button in enumerate(self._window_buttons):
            self._adaptive_visibility(button, index < window_count)
        self._adaptive_visibility(self.search_button, show_search)
        self._adaptive_visibility(self.more_apps_button, app_count < len(self._app_buttons))
        for label in self._status_labels.values():
            self._adaptive_visibility(label, not compact)
        suffix = "（%d）" % len(self._window_rows) if self._window_rows else ""
        self.windows_button.set_tooltip_text("运行中的窗口" + suffix)
        self.windows_button.get_accessible().set_name("运行中的窗口" + suffix)
        if self._keyboard_mode and (self.get_focus() is None or not self.get_focus().get_visible()):
            self.menu_button.grab_focus()

    @staticmethod
    def _adaptive_visibility(widget, visible):
        widget.set_no_show_all(not visible)
        widget.set_visible(visible)

    @staticmethod
    def _status_label(text):
        label = Gtk.Label(label=text)
        label.get_style_context().add_class("taskbar-status")
        label.set_tooltip_text(text)
        return label

    def _clear(self, box):
        for child in box.get_children():
            box.remove(child)

    def refresh_apps(self):
        self._clear(self.app_box)
        self._app_buttons = []
        self._app_entries = []
        for label, desktop, icon, command in FIXED_APPS:
            if desktop_entry_path(desktop) is None and not command:
                continue
            button = self._button("", icon, lambda anchor, cmd=command, name=label:
                                  self._launch_command(cmd, anchor, name), label)
            self._app_entries.append((label, command))
            self._app_buttons.append(button)
            self.app_box.pack_start(button, False, False, 0)
        self.app_box.show_all()

    def refresh_windows(self):
        current_id = x11_window_id(self.get_window())
        rows = [row for row in window_rows() if int(row["id"], 16) != current_id]
        if rows == self._window_rows:
            return True
        self._window_rows = rows
        focused = getattr(self.get_focus(), "ming_window_id", None)
        self._clear(self.window_box)
        self._window_buttons = []
        # Only visible inline slots need buttons. The overflow exposes every
        # remaining title without building a widget for every open window.
        for row in rows[:8]:
            title = row["title"]
            button = self._button("", window_icon_name(row["class"]),
                                  lambda anchor, wid=row["id"]: self._activate_window(wid, anchor), title)
            button.ming_window_id = row["id"]
            button.get_style_context().add_class("taskbar-window")
            self._window_buttons.append(button)
            self.window_box.pack_start(button, False, False, 0)
        self.window_box.show_all()
        self._apply_layout()
        if self._keyboard_mode and focused:
            candidate = next((w for w in self._window_buttons
                              if w.ming_window_id == focused and w.get_visible()), self.windows_button)
            candidate.grab_focus()
        return True

    def refresh_status(self):
        self.clock.set_text(time.strftime("%H:%M"))
        if not self._status_pending:
            self._status_pending = True

            def worker():
                status = run_json(["ming-device-control", "status", "--json"], timeout=4)
                GLib.idle_add(self._apply_status, status)

            threading.Thread(target=worker, daemon=True).start()
        return True

    def _apply_status(self, status):
        self._status_pending = False
        if self._destroyed:
            return GLib.SOURCE_REMOVE
        self._has_status = bool(status)
        ethernet, wifi, audio, battery = (
            status.get(key) or {} for key in ("ethernet", "wifi", "audio", "battery"))
        states = [part.get("state") for part in (ethernet, wifi) if isinstance(part, dict)]
        if "connected" in states or "ready" in states:
            network_text = "网络"
        else:
            network_text = "离线" if "disconnected" in states else "网络"
        audio_value = audio.get("value") if isinstance(audio, dict) else None
        audio_text = "音量 %s%%" % audio_value if isinstance(audio_value, int) else "音量"
        battery_value = battery.get("value") if isinstance(battery, dict) else None
        battery_text = "电源 %s%%" % battery_value if isinstance(battery_value, int) else "电源"
        self._status_labels["network"].set_text(network_text)
        self._status_labels["audio"].set_text(audio_text)
        self._status_labels["battery"].set_text(battery_text)
        return GLib.SOURCE_REMOVE

    def refresh_immersive(self):
        immersive = active_fullscreen_window()
        if immersive == self._immersive:
            return True
        self._immersive = immersive
        if immersive:
            self._leave_keyboard_mode()
            clear_workarea_strut(self.get_window())
            self.hide()
            log("taskbar hidden for fullscreen window")
        else:
            self._position_window()
            self.show_all()
            if self.get_window() is not None:
                _x, _y, width, height = monitor_geometry()
                set_workarea_strut(self.get_window(), width, height)
            log("taskbar restored after fullscreen window")
        return True

    def _show_feedback(self, anchor, text):
        if self._destroyed or self._immersive or not anchor.get_mapped():
            return
        if self._feedback:
            self._feedback.destroy()
        popup = Gtk.Popover.new(anchor)
        popup.set_modal(False)
        popup.set_position(Gtk.PositionType.TOP)
        label = Gtk.Label(label=text, margin=10, wrap=True, max_width_chars=36)
        popup.add(label)
        popup.show_all()
        popup.popup()
        self._feedback = popup

        def clear_later():
            if popup is self._feedback:
                self._feedback = None
                popup.destroy()
            return GLib.SOURCE_REMOVE

        GLib.timeout_add(2800, clear_later)

    def _launch_command(self, command, anchor, label):
        argv = command.split()  # All commands are fixed expressions in this file.
        child = launch(argv)
        if child is None:
            self._show_feedback(anchor, "无法启动%s。应用可能尚未安装。" % label)
            return
        style = anchor.get_style_context()
        style.add_class("taskbar-starting")

        def check_spawn():
            style.remove_class("taskbar-starting")
            code = child.poll()
            if code is not None and code != 0:
                self._show_feedback(anchor, "%s未能启动，请重试。" % label)
            return GLib.SOURCE_REMOVE

        GLib.timeout_add(STARTUP_PROBE_MS, check_spawn)

    def _activate_window(self, window_id, anchor):
        if not activate_window(window_id):
            self._show_feedback(anchor, "无法切换窗口。它可能已关闭。")

    def _open_drawer(self, button):
        self._launch_command("ming-app-drawer --toggle", button, "应用库")

    def _popup_actions(self, button, actions):
        menu = Gtk.Menu()
        for name, callback in actions:
            item = Gtk.MenuItem(label=name)
            if callback is None:
                item.set_sensitive(False)
            else:
                item.connect("activate", lambda _item, fn=callback: fn())
            menu.append(item)
        if self._menu:
            self._menu.destroy()
        self._menu = menu
        menu.attach_to_widget(button, None)

        def menu_closed(widget):
            self._menu = None
            widget.destroy()
            if self._keyboard_mode and button.get_visible():
                button.grab_focus()

        menu.connect("selection-done", menu_closed)
        menu.show_all()
        menu.popup_at_widget(button, Gdk.Gravity.NORTH, Gdk.Gravity.SOUTH, Gtk.get_current_event())

    def _app_actions(self, button, entries):
        return [(label, lambda cmd=command, name=label:
                 self._launch_command(cmd, button, name)) for label, command in entries]

    def _show_menu(self, button):
        entries = (("应用库", "ming-app-drawer --toggle"), ("设置", "ming-control-center"),
                   ("文件", "ming-files"), ("更新", "ming-control-center --page update"),
                   ("电源", "ming-power-action menu"))
        actions = self._app_actions(button, entries)
        actions.append(("用键盘操作任务栏", lambda: GLib.idle_add(self._enter_keyboard_mode)))
        self._popup_actions(button, actions)

    def _show_more_apps(self, button):
        self._popup_actions(button, self._app_actions(button, self._app_entries[self._app_inline_count:]))

    def _show_window_menu(self, button):
        actions = [(row["title"][:70], lambda wid=row["id"]: self._activate_window(wid, button))
                   for row in self._window_rows]
        self._popup_actions(button, actions or [("没有打开的窗口", None)])

    def _show_quick_settings(self, button):
        entries = [(label, "ming-control-center --page " + page) for label, page in
                   (("网络设置", "network"), ("声音设置", "sound"), ("显示与亮度", "display"))]
        actions = self._app_actions(button, entries)
        actions.append(("状态已更新" if self._has_status else "状态暂不可用", None))
        self._popup_actions(button, actions)

    def _enter_keyboard_mode(self):
        if not self._immersive and not self._keyboard_mode:
            self._previous_active = active_window_id()
            self._keyboard_mode = True
            self.set_accept_focus(True)
            self.present()
            self.menu_button.grab_focus()
        return GLib.SOURCE_REMOVE

    def _leave_keyboard_mode(self, restore=False):
        if self._keyboard_mode:
            self._keyboard_mode = False
            self.set_focus(None)
            self.set_accept_focus(False)
            if restore and self._previous_active:
                activate_window(self._previous_active)
            self._previous_active = None

    def _on_focus_out(self, _window, _event):
        if self._menu is None:
            self._leave_keyboard_mode()
        return False

    def _on_key_press(self, _window, event):
        if self._keyboard_mode and event.keyval == Gdk.KEY_Escape:
            self._leave_keyboard_mode(restore=True)
            return True
        if self._keyboard_mode and event.keyval in (Gdk.KEY_Left, Gdk.KEY_Right):
            direction = Gtk.DirectionType.LEFT if event.keyval == Gdk.KEY_Left else Gtk.DirectionType.RIGHT
            return self.child_focus(direction)
        return False

    def _on_destroy(self, _widget):
        self._destroyed = True
        for timer in self._timers:
            GLib.source_remove(timer)
        if self._menu:
            self._menu.destroy()
        if self._feedback:
            self._feedback.destroy()
            self._feedback = None
        for handler in self._screen_handlers:
            self.get_screen().disconnect(handler)
        clear_ready()
        clear_workarea_strut(self.get_window())
        if Gtk.main_level():
            Gtk.main_quit()


def build_parser():
    parser = argparse.ArgumentParser(prog="ming-taskbar")
    parser.add_argument("--check", action="store_true", help="检查是否能连接 X11")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.check:
        return 0 if Gtk.init_check([])[0] and isinstance(Gdk.Display.get_default(), GdkX11.X11Display) else 1
    instance = SingleInstance()
    if not instance.acquire():
        return 0
    try:
        clear_ready()
        Gtk.init([])
        taskbar = MingTaskbar()
        signal.signal(signal.SIGTERM, lambda *_args: taskbar.destroy())
        signal.signal(signal.SIGINT, lambda *_args: taskbar.destroy())
        taskbar.show_all()
        while Gtk.events_pending():
            Gtk.main_iteration_do(False)
        mark_ready()
        Gtk.main()
    except Exception as exc:
        log("taskbar exited with error: %s" % exc)
        return 1
    finally:
        clear_ready()
        instance.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
