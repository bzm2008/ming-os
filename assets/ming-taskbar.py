#!/usr/bin/env python3
"""Ming OS GTK3/X11 bottom taskbar.

The taskbar is deliberately a small user-session process.  It owns only its
window and launches existing Ming entry points; privileged device changes stay
behind the established settings/device-control backends.
"""

import argparse
import fcntl
import importlib.util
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
TASKBAR_WIDTH = 1120
TASKBAR_HEIGHT = 56
TASKBAR_MARGIN = 10
REFRESH_MS = 1500
STATUS_REFRESH_MS = 8000
IMMERSIVE_REFRESH_MS = 500
BUTTON_SLOT = 40
CORNER_RADIUS = 16
MIN_MONITOR_MARGIN = 8
STARTUP_PROBE_MS = 700

FIXED_APPS = (
    ("设置", "ming-settings.desktop", "preferences-system-symbolic", "ming-control-center"),
    ("文件", "ming-files.desktop", "system-file-manager-symbolic", "ming-files"),
    ("若蘅", "ming-firefox.desktop", "web-browser-symbolic", "ming-firefox"),
    ("商店", "ming-store.desktop", "system-software-install-symbolic", "ming-store"),
    ("终端", "ming-terminal.desktop", "utilities-terminal-symbolic", "ming-terminal"),
)
PINNED_CLASSES = {
    "ming-settings.desktop": {"ming-settings", "ming-control-center", "org.ming.settings", "os.ming.settings", "uno.scallion.mingsettings", "mingsettings"},
    "ming-files.desktop": {"ming-files", "thunar", "org.xfce.thunar"},
    "ming-firefox.desktop": {"ming-firefox", "firefox", "firefox-esr", "org.mozilla.firefox"},
    "ming-store.desktop": {"ming-store", "org.ming.store", "os.ming.store"},
    "ming-terminal.desktop": {"ming-terminal", "xfce4-terminal"},
}


def window_group(row):
    """Match trusted aliases exactly; a title never determines the application."""
    value = row["class"].strip().casefold()
    # wmctrl emits instance.class; test the class first when it is known.
    parts = value.split(".")
    known = dict.fromkeys([value] + [".".join(parts[i:]) for i in range(1,len(parts))]
                          + [".".join(parts[:i]) for i in range(len(parts)-1,0,-1)])
    for alias in known:
        for entry, aliases in PINNED_CLASSES.items():
            if alias in aliases:
                return entry
    return value or row["id"]


def group_windows(rows):
    grouped = {}
    for row in rows:
        grouped.setdefault(window_group(row), []).append(row)
    return grouped


def window_key(value):
    try:
        return int(value, 16)
    except (TypeError, ValueError):
        return None


def network_status(rows):
    """Read only connection type/state, not SSIDs or interface names."""
    choices = {}
    for line in rows.splitlines():
        kind, separator, state = line.partition(":")
        if separator and kind in ("ethernet", "wifi"):
            choices.setdefault(kind, set()).add(state.casefold())
    if any(x.startswith("connected") for x in choices.get("ethernet", ())):
        return "有线"
    if any(x.startswith("connected") for x in choices.get("wifi", ())):
        return "无线"
    return "离线" if choices else "网络未知"


def describe_device_status(status):
    def part(key):
        value = status.get(key)
        return value if isinstance(value, dict) else {}
    eth, audio, battery = (part(k) for k in ("ethernet", "audio", "battery"))
    def percent(value, upper=100):
        return value if type(value) is int and 0 <= value <= upper else None
    devices = eth.get("devices")
    wired_connected = isinstance(devices, list) and any(
        isinstance(device, dict) and str(device.get("state","")).casefold().startswith("connected")
        for device in devices)
    network = status.get("dock_network")
    if network not in ("有线", "无线", "离线"):
        network = "有线" if wired_connected else "网络未知"
    audio_value = percent(audio.get("value"), upper=300)
    volume = "静音" if audio.get("output_muted") is True or audio.get("state") == "muted" else (
        "音量 %d%%" % audio_value if audio_value is not None else "音量未知")
    battery_value = percent(battery.get("value"))
    charge = ("电池 %d%%" % battery_value if battery_value is not None else "电池未知") if battery.get("portable") is True else ""
    return {"network": network, "audio": volume, "battery": charge}



def status_icon(key, text):
    """Pick a symbolic icon from the already-sanitised status string."""
    if key == "network":
        if text == "有线":
            return "network-wired-symbolic"
        if text == "无线":
            return "network-wireless-symbolic"
        return "network-offline-symbolic"
    if key == "audio":
        if text == "静音":
            return "audio-volume-muted-symbolic"
        match = re.search(r"(\d+)%", text or "")
        value = int(match.group(1)) if match else None
        if value is None:
            return "audio-volume-medium-symbolic"
        if value < 34:
            return "audio-volume-low-symbolic"
        return "audio-volume-high-symbolic" if value < 100 else "audio-volume-overamplified-symbolic"
    if key == "battery":
        match = re.search(r"(\d+)%", text or "")
        if match is None:
            return "battery-missing-symbolic"
        value = int(match.group(1))
        if value < 15:
            return "battery-empty-symbolic" if value < 5 else "battery-low-symbolic"
        if value < 40:
            return "battery-caution-symbolic"
        if value < 80:
            return "battery-good-symbolic"
        return "battery-full-symbolic"
    return "dialog-information-symbolic"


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
    return min(screen_cap, TASKBAR_WIDTH, max(620, int(width * 0.90)))


def load_dock_tokens():
    tokens = {"surface_elevated":"#FBFDFB", "surface_subtle":"#EEF5F1", "text":"#1B2320",
              "muted":"#5B6B64", "accent_strong":"#1F7668", "border":"#D7E4DE",
              "focus_ring":"#187566", "radius_control":"10px", "type_caption":"12px",
              "on_action":"#FFFFFF", "action_hover":"#185C52"}
    for path in (pathlib.Path(__file__).with_name("ming-ui-tokens.py"), pathlib.Path("/usr/local/lib/ming-os/ming-ui-tokens.py")):
        if not path.is_file():
            continue
        try:
            spec = importlib.util.spec_from_file_location("ming_ui_tokens", path)
            obj = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(obj)
            tokens.update(obj.TOKENS)
            break
        except (ImportError, AttributeError, TypeError, OSError):
            continue
    return tokens


COMPACT_WIDTH = 705
# Narrow chrome budget: menu, labeled 应用 entrance, both overflow buttons,
# quick settings, one primary status icon and the text clock.  The duplicated
# date row and the secondary device icons are dropped at this width, so the
# dock's real minimum stays below the 8px-per-side screen margin.
COMPACT_RESERVED = 254
WIDE_RESERVED = 512
# Medium docks (e.g. 820px) still carry the full status group, so the wide
# reserve leaves almost nothing for running windows.  Between the compact and
# the wide dock we keep the new status design only for the primary device and
# drop the duplicated date row plus the secondary device rows; the reserve below
# is the real width of that chrome, not a guess.
MEDIUM_WIDTH = 980
MEDIUM_FIXED = 184      # menu, labeled 应用 drawer, app overflow, divider, window overflow
MEDIUM_GAPS = 56        # seven root gaps at the wide 8px spacing
MEDIUM_PADDING = 16     # dock padding on both ends
MEDIUM_STATUS = 158     # quick settings, primary status icon + value, time-only clock
MEDIUM_RESERVED = MEDIUM_FIXED + MEDIUM_GAPS + MEDIUM_PADDING + MEDIUM_STATUS
# Below this width there is no room for even one inline app; everything goes
# to the overflow button instead of forcing the window wider than the screen.
COMPACT_APP_FLOOR_WIDTH = 240


def layout_budget(width, app_count, window_count):
    """Capacity plan. Preserve clock, menu, quick settings and both overflow lists."""
    compact = width < COMPACT_WIDTH
    show_search = True  # The labeled Applications entrance is always visible.
    # Reserve fixed controls, clock (time + date on wide docks, time only when
    # compact), and the bounded device status group (icon + value per row on
    # wide docks, primary icon + value only on medium docks, primary icon only
    # when compact).
    if compact:
        reserved = COMPACT_RESERVED
    elif width < MEDIUM_WIDTH:
        reserved = MEDIUM_RESERVED
    else:
        reserved = WIDE_RESERVED
    slots = max(0, (width - reserved) // BUTTON_SLOT)
    # On constrained screens keep at least one essential pinned app inline;
    # every hidden launch / window remains reachable through the same buttons.
    if compact and app_count and width >= COMPACT_APP_FLOOR_WIDTH:
        slots = max(1, slots)
    app_slots = min(app_count, slots)
    return app_slots, min(window_count, max(0, slots - app_slots)), compact, show_search


WEEKDAYS_ZH = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def zh_date_text(moment=None):
    """Chinese month/day plus weekday, independent of the process locale."""
    moment = moment or time.localtime()
    return "%02d月%02d日 %s" % (moment.tm_mon, moment.tm_mday, WEEKDAYS_ZH[moment.tm_wday % 7])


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
        shell = {"mingtaskbar","ming-taskbar","desktop","xfdesktop","plank","xfce4-panel",
                 "ming-phone-desktop","nemo-desktop","pcmanfm-desktop"}
        if not title or set(wm_class.casefold().split(".")) & shell:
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
    if "onlyoffice" in name or "desktopeditors" in name or "papyrus" in name:
        return "x-office-document-symbolic"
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
        self.ui_tokens = load_dock_tokens()
        self._app_buttons = []
        self._window_buttons = []
        self._window_rows = None
        self._active_window = None
        self._groups = {}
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
            window_color.parse(self.ui_tokens["surface_subtle" if self.low_resource else "surface_elevated"])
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
            surface = self.ui_tokens["surface_subtle"]
            shadow = "0 2px 8px rgba(24, 74, 65, 0.18)"
        else:
            # Keep the normal surface opaque as well.  VirtualBox/XRender
            # sessions may have no compositor, in which case a translucent
            # GTK surface renders as a black rectangle instead of glass.
            surface = self.ui_tokens["surface_elevated"]
            shadow = "0 5px 22px rgba(24, 74, 65, 0.22)"
        return """
        #ming-taskbar {{ background-color: {surface}; border: 1px solid {border};
            border-radius: {radius}px; box-shadow: {shadow}; padding: 6px 10px; }}
        #ming-taskbar.dock-compact {{ padding: 5px 6px; }}
        #ming-taskbar.dock-compact button {{ padding: 3px 3px 2px 3px; min-width: 20px; min-height: 26px; }}
        #ming-taskbar.dock-compact .taskbar-clock-box {{ padding: 0 3px; }}
        #ming-taskbar button {{ color: {text}; background: transparent; border: 0; border-radius: {radius_control};
            border-bottom: 3px solid transparent;
            padding: 4px 6px 2px 6px; min-width: 24px; min-height: 28px; }}
        #ming-taskbar button:hover {{
            background: alpha({accent_strong}, 0.14);
        }}
        #ming-taskbar button.taskbar-launcher {{
            background: {accent_strong}; color: {on_action};
        }}
        #ming-taskbar button.taskbar-launcher:hover {{
            background: {action_hover};
        }}
        #ming-taskbar button.taskbar-shortcut {{
            color: {accent_strong};
        }}
        #ming-taskbar button.taskbar-overflow {{
            background: alpha({accent_strong}, 0.08); color: {accent_strong};
        }}
        #ming-taskbar button.taskbar-overflow:hover {{
            background: alpha({accent_strong}, 0.16);
        }}
        #ming-taskbar button.taskbar-window {{
            background: alpha({accent_strong}, 0.08);
        }}
        #ming-taskbar button.taskbar-window:hover, #ming-taskbar button:checked {{
            background: alpha({accent_strong}, 0.17);
        }}
        #ming-taskbar button.taskbar-starting {{
            background: alpha({accent_strong}, 0.20);
            color: {text}; box-shadow: inset 0 -2px {accent_strong};
        }}
        #ming-taskbar button:focus, #ming-taskbar button.taskbar-window:focus,
        #ming-taskbar button.taskbar-starting:focus {{
            box-shadow: inset 0 0 0 2px {focus_ring};
        }}
        #ming-taskbar button.taskbar-launcher:focus {{
            box-shadow: inset 0 0 0 2px {on_action};
        }}
        #ming-taskbar button.taskbar-drawer {{ background: {surface_subtle}; color: {accent_strong}; }}
        #ming-taskbar button.taskbar-drawer:hover {{ background: alpha({accent_strong}, 0.20); }}
        #ming-taskbar button.taskbar-running {{ border-bottom-color: alpha({accent_strong}, 0.45); }}
        #ming-taskbar button.taskbar-active, #ming-taskbar button.taskbar-active:hover {{
            background: alpha({accent_strong}, 0.18); border-bottom-color: {accent_strong};
        }}
        #ming-taskbar .dock-count {{ color: {accent_strong}; font-size: {type_caption}; font-weight: bold; }}
        #ming-taskbar .taskbar-divider {{ background-color: alpha({accent_strong}, 0.35); }}
        #ming-taskbar .taskbar-label {{ color: {text}; font-size: {type_caption}; }}
        #ming-taskbar .taskbar-status {{ color: {muted}; font-size: {type_caption}; }}
        #ming-taskbar .taskbar-status-icon {{ color: {muted}; padding-right: 1px; }}
        #ming-taskbar .taskbar-clock {{ color: {text}; font-size: {type_label}; font-weight: 700; }}
        #ming-taskbar .taskbar-date {{ color: {muted}; font-size: {type_caption}; }}
        #ming-taskbar .taskbar-clock-box {{ padding: 0 6px; }}
        """.format(**(self.ui_tokens | {"surface": surface, "shadow": shadow, "radius": CORNER_RADIUS if cairo else 0}))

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
        # GTK3 refuses to shrink below the children's natural minimum, so the
        # mapped window can still exceed the plan.  Re-apply the geometry once
        # the compact layout has been allocated.
        GLib.idle_add(self._enforce_width, taskbar_width)
        self.move(x + max(0, (width - taskbar_width) // 2), y + height - TASKBAR_HEIGHT - TASKBAR_MARGIN)

    def _enforce_width(self, target_width):
        """Never let the realized dock exceed the planned width."""
        if self._destroyed:
            return False
        if self.get_allocated_width() > target_width:
            self.set_size_request(target_width, TASKBAR_HEIGHT)
            self.resize(target_width, TASKBAR_HEIGHT)
            native = self.get_window()
            if native is not None:
                try:
                    native.resize(target_width, TASKBAR_HEIGHT)
                except (AttributeError, TypeError):
                    pass
        return False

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
        button.ming_icon_box = box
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
        self.root_box = root

        self.menu_button = self._button("", "ming-os-menu", self._show_menu, "Ming 菜单")
        if not Gtk.IconTheme.get_default().has_icon("ming-os-menu"):
            image = self.menu_button.get_child().get_children()[0]
            image.set_from_icon_name("open-menu-symbolic", Gtk.IconSize.BUTTON)
        self.menu_button.get_style_context().add_class("taskbar-launcher")
        root.pack_start(self.menu_button, False, False, 0)
        self.search_button = self._button("应用", "view-grid-symbolic", self._open_drawer, "应用 · 打开抽屉和搜索")
        self.search_button.get_style_context().add_class("taskbar-drawer")
        root.pack_start(self.search_button, False, False, 0)

        self.app_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        root.pack_start(self.app_box, False, False, 0)
        self.more_apps_button = self._button("", "view-more-symbolic", self._show_more_apps, "更多固定应用")
        self.more_apps_button.get_style_context().add_class("taskbar-overflow")
        root.pack_start(self.more_apps_button, False, False, 0)
        self.app_separator = Gtk.Separator(orientation=Gtk.Orientation.VERTICAL)
        self.app_separator.get_style_context().add_class("taskbar-divider")
        self.app_separator.set_margin_top(12)
        self.app_separator.set_margin_bottom(12)
        root.pack_start(self.app_separator, False, False, 0)
        self.window_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        root.pack_start(self.window_box, False, False, 0)
        self.windows_button = self._button("0", "view-list-symbolic", self._show_window_menu, "运行中的窗口")
        self.windows_button.get_style_context().add_class("taskbar-overflow")
        self.window_total = self.windows_button.ming_icon_box.get_children()[-1]
        root.pack_start(self.windows_button, False, False, 0)

        self.status_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        root.pack_end(self.status_box, False, False, 0)
        self.quick_button = self._button("", "preferences-system-symbolic", self._show_quick_settings, "快速设置")
        self.quick_button.get_style_context().add_class("taskbar-shortcut")
        self.status_box.pack_start(self.quick_button, False, False, 0)
        # Each device row is an icon plus a short value: scannable at a glance,
        # and the icon alone still reads when the dock is too narrow for text.
        self._status_icons = {}
        for key, text, icon in (("network", "网络", "network-offline-symbolic"),
                                ("audio", "音量", "audio-volume-muted-symbolic"),
                                ("battery", "电源", "battery-missing-symbolic")):
            pair = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
            image = Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.MENU)
            image.get_style_context().add_class("taskbar-status-icon")
            image.set_pixel_size(16)
            label = self._status_label(text)
            self._status_labels[key] = label
            pair.pack_start(image, False, False, 0)
            pair.pack_start(label, False, False, 0)
            self._status_icons[key] = image
            pair.ming_key = key
            self.status_box.pack_start(pair, False, False, 0)
            pair.set_no_show_all(True)
            pair.hide()
            label.ming_pair = pair
        self.clock_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.clock_box.get_style_context().add_class("taskbar-clock-box")
        self.clock_box.set_valign(Gtk.Align.CENTER)
        self.clock = Gtk.Label(label="--:--")
        self.clock.get_style_context().add_class("taskbar-clock")
        self.clock.set_xalign(1.0)
        self.date = Gtk.Label(label="")
        self.date.get_style_context().add_class("taskbar-date")
        self.date.set_xalign(1.0)
        self.clock_box.pack_start(self.clock, False, False, 0)
        self.clock_box.pack_start(self.date, False, False, 0)
        self.status_box.pack_end(self.clock_box, False, False, 2)
        self.refresh_apps()
        self.refresh_windows()
        self.refresh_status()

    def _apply_layout(self):
        app_count, window_count, compact, show_search = layout_budget(
            self._target_width, len(self._app_buttons), len(self._window_buttons))
        self._app_inline_count = app_count
        # Only the wide dock can afford the full status group and the date row
        # next to the window rows; medium docks keep the primary device value.
        wide = self._target_width >= MEDIUM_WIDTH
        self.root_box.set_spacing(2 if compact else 8)
        self.status_box.set_spacing(2 if compact else 6)
        # The date row duplicates information the clock already carries and the
        # secondary device icons are optional: drop both on narrow screens so the
        # real GTK minimum width stays inside the 8px side margins.
        self._adaptive_visibility(self.date, wide)
        for key in ("audio", "battery"):
            pair = self._status_labels[key].ming_pair
            if not wide:
                self._adaptive_visibility(pair, False)
        context = self.get_style_context()
        (context.add_class if compact else context.remove_class)("dock-compact")
        for index, button in enumerate(self._app_buttons):
            self._adaptive_visibility(button, index < app_count)
        for index, button in enumerate(self._window_buttons):
            self._adaptive_visibility(button, index < window_count)
        self._adaptive_visibility(self.search_button, show_search)
        self._adaptive_visibility(self.more_apps_button, app_count < len(self._app_buttons))
        self._adaptive_visibility(self.app_separator, bool(app_count and window_count))
        for key, label in self._status_labels.items():
            pair = label.ming_pair
            # Narrow dock: primary icon only. Medium dock: primary icon plus
            # value. Wide dock: icon plus value for every device.
            shown = bool(label.get_text()) and (wide or key == "network")
            self._adaptive_visibility(pair, shown)
            self._adaptive_visibility(label, not compact and bool(label.get_text()))
        total = len(self._window_rows or [])
        self.window_total.set_text(str(total) if total < 100 else "99+")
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
        self._app_keys = []
        for label, desktop, icon, command in FIXED_APPS:
            if desktop_entry_path(desktop) is None and not command:
                continue
            button = self._button("", icon, lambda anchor, key=desktop, cmd=command, name=label:
                                  self._open_app(anchor, key, name, cmd), label)
            self._app_entries.append((label, command))
            self._app_keys.append(desktop)
            self._install_window_count(button)
            self._app_buttons.append(button)
            self.app_box.pack_start(button, False, False, 0)
        self.app_box.show_all()

    @staticmethod
    def _install_window_count(button):
        badge = Gtk.Label()
        badge.get_style_context().add_class("dock-count")
        badge.set_no_show_all(True)
        button.ming_icon_box.pack_start(badge, False, False, 0)
        button.ming_badge = badge

    @staticmethod
    def _render_app_state(button, rows, label, active):
        context = button.get_style_context()
        for name, enabled in (("taskbar-running", bool(rows)), ("taskbar-active", any(
                active is not None and window_key(row["id"]) == active for row in rows))):
            (context.add_class if enabled else context.remove_class)(name)
        badge = button.ming_badge
        badge.set_text(str(len(rows)) if len(rows) < 100 else "99+")
        badge.set_visible(len(rows) > 1)
        title = label + (" · %d 个窗口" % len(rows) if rows else "")
        if context.has_class("taskbar-active"):
            title += " · 当前"
        button.set_tooltip_text(title)
        button.get_accessible().set_name(title)

    def _open_app(self, anchor, key, label, command=None):
        rows = self._groups.get(key, ())
        if len(rows) == 1:
            self._activate_window(rows[0]["id"], anchor)
        elif rows:
            actions = self._window_actions(anchor, rows)
            if command:
                actions.append(("打开应用", lambda: self._launch_command(command, anchor, label)))
            self._popup_actions(anchor, actions)
        elif command:
            self._launch_command(command, anchor, label)

    def refresh_windows(self):
        current_id = x11_window_id(self.get_window())
        rows = [row for row in window_rows() if window_key(row["id"]) != current_id]
        if self._keyboard_mode:
            active = window_key(self._previous_active)
        else:
            active = window_key(active_window_id())
        if rows == self._window_rows and active == self._active_window:
            return True
        changed = rows != self._window_rows
        self._window_rows = rows
        self._active_window = active
        self._groups = group_windows(rows)
        focused = getattr(self.get_focus(), "ming_group_key", None)
        if changed:
            self._clear(self.window_box)
            self._window_buttons = []
            for key, group in [(k, v) for k, v in self._groups.items() if k not in self._app_keys][:8]:
                button = self._button("", window_icon_name(group[0]["class"]),
                                      lambda anchor, group_key=key: self._open_app(anchor, group_key, ""), group[0]["title"])
                button.ming_group_key = key
                button.get_style_context().add_class("taskbar-window")
                self._install_window_count(button)
                self._window_buttons.append(button)
                self.window_box.pack_start(button, False, False, 0)
            self.window_box.show_all()
        for key, button, (label, _cmd) in zip(self._app_keys, self._app_buttons, self._app_entries):
            self._render_app_state(button, self._groups.get(key, ()), label, active)
        for button in self._window_buttons:
            group = self._groups[button.ming_group_key]
            self._render_app_state(button, group, group[0]["title"], active)
        self._apply_layout()
        if changed and self._keyboard_mode and focused:
            candidate = next((w for w in self._window_buttons
                              if w.ming_group_key == focused and w.get_visible()), self.windows_button)
            candidate.grab_focus()
        return True

    def refresh_status(self):
        self.clock.set_text(time.strftime("%H:%M"))
        self.date.set_text(zh_date_text())
        if not self._status_pending:
            self._status_pending = True

            def worker():
                status = run_json(["ming-device-control", "status", "--json"], timeout=4)
                network = run_command(["env", "LC_ALL=C", "nmcli", "-t", "-f", "TYPE,STATE", "device", "status"], timeout=1)
                if network is not None and network.returncode == 0:
                    status["dock_network"] = network_status(network.stdout)
                GLib.idle_add(self._apply_status, status)

            threading.Thread(target=worker, daemon=True).start()
        return True

    def _apply_status(self, status):
        self._status_pending = False
        if self._destroyed:
            return GLib.SOURCE_REMOVE
        self._has_status = bool(status)
        devices = describe_device_status(status)
        for key, text in devices.items():
            label = self._status_labels[key]
            label.set_text(text)
            label.set_tooltip_text(text or None)
            label.ming_pair.set_tooltip_text(text or None)
            self._status_icons[key].set_from_icon_name(status_icon(key, text), Gtk.IconSize.MENU)
        self._apply_layout()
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
            is_current = self._menu is widget
            if is_current:
                self._menu = None
            widget.destroy()
            if is_current and self._keyboard_mode and button.get_visible():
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
        def choose(key, label, command):
            # GTK delivers selection-done after activate; let the previous
            # overflow menu close before opening a multi-window chooser.
            def act():
                if not self._destroyed:
                    self._open_app(button, key, label, command)
                return GLib.SOURCE_REMOVE
            GLib.idle_add(act)
        hidden = list(zip(self._app_keys, self._app_entries))[self._app_inline_count:]
        self._popup_actions(button, [(label, lambda k=key, c=command, n=label: choose(k,n,c))
                                     for key, (label, command) in hidden])

    def _window_actions(self, button, rows):
        return [((("当前 · " if self._active_window == window_key(row["id"]) else "") + row["title"])[:70],
                 lambda wid=row["id"]: self._activate_window(wid, button)) for row in rows]

    def _show_window_menu(self, button):
        self._popup_actions(button, self._window_actions(button, self._window_rows or []) or [("没有打开的窗口", None)])

    def _show_quick_settings(self, button):
        entries = [(label, "ming-control-center --page " + page) for label, page in
                   (("网络设置", "network"), ("声音设置", "sound"), ("显示与亮度", "display"))]
        actions = self._app_actions(button, entries)
        details = [label.get_text() for label in self._status_labels.values() if label.get_text()]
        actions += [(value, None) for value in details] if details else [("状态暂不可用", None)]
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

    def _keyboard_controls(self):
        ordered = [self.menu_button, self.search_button, *self._app_buttons,
                   self.more_apps_button, *self._window_buttons,
                   self.windows_button, self.quick_button]
        return [button for button in ordered if button.get_visible() and button.is_sensitive()]

    def _on_key_press(self, _window, event):
        if not self._keyboard_mode:
            return False
        if event.keyval == Gdk.KEY_Escape:
            self._leave_keyboard_mode(restore=True)
            return True
        controls = self._keyboard_controls()
        if not controls:
            return False
        if event.keyval == Gdk.KEY_Home:
            controls[0].grab_focus()
        elif event.keyval == Gdk.KEY_End:
            controls[-1].grab_focus()
        elif event.keyval in (Gdk.KEY_Left, Gdk.KEY_Right):
            current = self.get_focus()
            step = -1 if event.keyval == Gdk.KEY_Left else 1
            index = controls.index(current) if current in controls else (-1 if step > 0 else 0)
            controls[(index + step) % len(controls)].grab_focus()
        else:
            return False
        return True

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
