#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Ming OS 统一设置中心 (Settings Hub) — GTK4 / libadwaita
# 面向数字难民的单窗口全图形设置。零命令行：所有操作封装为按钮/开关/滑块。
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk, Adw, GLib, Gio, Gdk, Pango
import subprocess
import os
import signal
import json
import getpass
import importlib.util
import threading
import tempfile
import shutil
import re
import sys
import stat
import time
from pathlib import Path


def load_touch_controls():
    # The greeter and first-boot UI import this same root-owned module.
    # Older systems without it must keep accepting physical keyboard input.
    path = Path("/usr/lib/ming-os/lightdm27/touch27.py")
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("ming_touch27", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


TOUCH = load_touch_controls()


def touchscreen_status():
    row = Adw.ActionRow(title="触摸屏", subtitle="正在检查输入设备…")
    button = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="重新检查触摸屏",
                        valign=Gtk.Align.CENTER, width_request=44, height_request=44)
    row.add_suffix(button)
    seat = row.get_display().get_default_seat()
    generation = GenerationState()
    handlers = []

    def refresh(*_):
        token = generation.begin()

        def done(nodes, error):
            if not row.get_mapped() or not generation.accept(token):
                return
            devices = seat.get_devices(Gdk.SeatCapabilities.TOUCH) if seat else []
            active = sum(d.get_source() == Gdk.InputSource.TOUCHSCREEN for d in devices)
            row.set_subtitle(TOUCH.touch_summary(nodes or (0, 0, 1), active))

        run_task_async(lambda: TOUCH.touch_nodes(os.getenv("XDG_SEAT") or "seat0"), done)

    def watch(*_):
        if seat:
            for event in ("device-added", "device-removed"):
                handlers.append(seat.connect(event, refresh))
        refresh()

    def stop(*_):
        generation.begin()
        while handlers:
            seat.disconnect(handlers.pop())

    row.connect("map", watch)
    row.connect("unmap", stop)
    button.connect("clicked", refresh)
    return row


def load_ui_tokens():
    """Load the shared Ming Mint palette, with an installed-path fallback."""
    candidates = (
        Path(__file__).with_name("ming-ui-tokens.py"),
        Path("/usr/local/lib/ming-os/ming-ui-tokens.py"),
    )
    for path in candidates:
        if not path.is_file():
            continue
        try:
            spec = importlib.util.spec_from_file_location("ming_ui_tokens", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            if isinstance(module.TOKENS, dict):
                return module.TOKENS
        except (AttributeError, OSError, TypeError):
            continue
    return {
        "canvas": "#F4F7F3", "surface": "#FFFFFF", "surface_elevated": "#FBFDFB",
        "surface_subtle": "#EEF5F1", "accent": "#2F8A7D", "accent_strong": "#1F7668",
        "text": "#1B2320", "muted": "#5B6B64", "success": "#2E8B68",
        "warning": "#B7791F", "danger": "#C24B4B", "focus": "#3AAE99",
        "border": "#D7E4DE", "shadow": "#17483C",
    }


TOKENS = load_ui_tokens()

USER = getpass.getuser()
HOME = os.path.expanduser("~")
SETTINGS_BACKEND = "/usr/local/lib/ming-os/ming-settings-backend"
TOKENS_GENERATOR = "/usr/local/bin/ming-tokens-gen"
TIME_SYNC_HELPER = "/usr/local/sbin/ming-time-sync"
DISPLAY_CONTROL_HELPER = "/usr/local/bin/ming-display-control"
STORAGE_STATUS_HELPER = "/usr/local/bin/ming-storage-status"
APPEARANCE_CONTROL_HELPER = "/usr/local/bin/ming-appearance-control"
INPUT_CONTROL_PATH = "/usr/local/sbin/ming-input-control"
APPEARANCE_THEMES = ["system", "light", "dark"]
APPEARANCE_FONT_SIZES = [10, 11, 12, 14, 16]
WALLPAPER_DIR = "/usr/share/backgrounds/ming-os"
BUILTIN_WALLPAPERS = {
    "default": "/usr/share/backgrounds/ming-os/default.png",
    "light": "/usr/share/backgrounds/ming-os/default-light.png",
    "dark": "/usr/share/backgrounds/ming-os/default-dark.png",
    "2640": "/usr/share/backgrounds/ming-os/default-2640.png",
    "macos": "/usr/share/backgrounds/ming-os/default-macos.png",
}
APPEARANCE_WALLPAPERS = list(BUILTIN_WALLPAPERS)
WALLPAPER_IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg")
LIBINPUT_PROPERTIES = {
    "left_handed": ("libinput Left Handed Enabled",),
    "natural_scroll": ("libinput Natural Scrolling Enabled",),
    "tap": ("libinput Tapping Enabled",),
    "disable_while_typing": ("libinput Disable While Typing Enabled",),
}
MAX_ACCOUNT_PASSWORD_BYTES = 1024
SCALE_PREFERENCE_PATH = os.path.join(HOME, ".config", "ming-os", "scale-preference.json")
DEVICE_CONTROL_PATHS = [
    "/usr/local/lib/ming-os/ming-device-control.py",
    "/usr/local/bin/ming-device-control",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "ming-device-control.py"),
]
_DEVICE_CONTROL_MODULE = None
_DEVICE_CONTROL_LOADED = False
_DEVICE_CONTROL_LOADING = False
_DEVICE_CONTROL_CONDITION = threading.Condition()
FEEDBACK_LOG = os.path.join(HOME, ".cache", "ming-os", "settings-feedback.log")
WIFI_CONNECT_LOG = os.path.join(
    HOME, ".local", "state", "ming-os", "wifi-connect.jsonl")
MING_LOGO_PATH = "/usr/share/pixmaps/ming-os-logo.png"
NATIVE_WALLPAPER = "/usr/share/backgrounds/ming/terrace.png"


def local_account_label():
    """A personal display label only. Never use it as a permission check."""
    try:
        uid = os.getuid()
        owner = Path("/home/.ming-first-run/installation.json")
        if (not owner.is_symlink() and owner.stat().st_uid == 0
                and owner.stat().st_size < 4096):
            data = json.loads(owner.read_text())
            if (data.get("uid") == uid and data.get("profile_inode") == Path.home().stat().st_ino
                    and Path.home().stat().st_uid == uid):
                return "这台电脑的拥有者"
    except (OSError, AttributeError, TypeError, ValueError):
        pass
    return "本机账户"


def native_config(name):
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "ming" / name


def read_preferences(path):
    try:
        limit = 16384 if path.name == "search.json" else 1024 * 1024
        if path.is_symlink() or path.stat().st_size > limit or not path.is_file():
            raise ValueError("设置文件格式或大小不受支持。")
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError("无法识别原有设置。")
    return data


SOUND_SWITCH_KEYS = frozenset((
    "audio.system_sounds", "audio.sound_screenshot", "audio.sound_storage_ready",
    "audio.sound_storage_ejected", "audio.sound_task_complete",
))

PRESENTATION = {
    "dock.layout": ("split", "classic", "unified"),
    "appearance.glass": ("auto", "full", "lite", "solid"),
    "appearance.cursor_theme": ("MingJade", "Adwaita"),
}
# Logical units. Parent containers own the gutter, never both children.
SPACE = dict(tight=4, item=8, line=12, section=16, block=24, page=32)


def settings_thresholds(scale, label_width):
    """Minimum space for navigation + detail, then for a full history header."""
    scale = min(2.0, max(1.0, scale))
    sidebar = max(221, min(320, label_width + 2 * SPACE["block"] + 32))
    single = sidebar + 524 + round(192 * (scale - 1))
    return sidebar, single, max(single, sidebar + 679)


def settings_measures(width, scale, label_width):
    """Budget both panes from the current window and local text metrics."""
    sidebar, single, full = settings_thresholds(scale, label_width)
    narrow = width < single
    compact = width < full
    # Keep the selection and content in the same NavigationSplitView.
    available = width if narrow else width - sidebar
    search = min(320, max(100, available - (196 if compact else 368)))
    return narrow, compact, sidebar, search


def save_preference(path, key, value, *, wallpaper_fit=None, expected_settings=None):
    """Share the shell/OOBE lock across read, merge, atomic replacement and verification."""
    import fcntl
    if wallpaper_fit is not None and (key != "appearance.wallpaper" or wallpaper_fit not in ("cover", "contain", "center")):
        raise ValueError("无效的壁纸布局。")
    if key == "appearance.developer_visible" and type(value) is not bool:
        raise ValueError("无法保存开发者工具的显示偏好。")
    if key in SOUND_SWITCH_KEYS and type(value) is not bool:
        raise ValueError("系统音效开关需要布尔值。")
    if key == "appearance.cursor_size" and (type(value) is not int or not 8 <= value <= 256):
        raise ValueError("不支持的指针大小。")
    if key in PRESENTATION and value not in PRESENTATION[key]:
        raise ValueError("不支持的外观选项。")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = os.open(str(path) + ".lock", os.O_RDONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(lock, "r") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        data = read_preferences(path)
        if expected_settings is not None and data != expected_settings:
            raise ValueError("导入期间设置已变更，已保留新选择。")
        section, _, name = key.rpartition(".")
        target = data.setdefault(section, {}) if section else data
        if not isinstance(target, dict):
            raise ValueError("无法识别原有设置。")
        target[name] = value
        if wallpaper_fit is not None:
            target["wallpaper_fit"] = wallpaper_fit
            data.pop("appearance.wallpaper_fit", None)
        if section:
            # Older flat keys take precedence in some components.
            data.pop(key, None)
        with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8",
                                         delete=False) as stream:
            temporary = Path(stream.name)
            try:
                json.dump(data, stream, ensure_ascii=False, allow_nan=False, indent=2)
                stream.flush()
                if stream.tell() > (16384 if path.name == "search.json" else 1024 * 1024):
                    raise ValueError("设置文件过大。")
                os.fsync(stream.fileno())
                os.replace(temporary, path)
                directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
            finally:
                temporary.unlink(missing_ok=True)
        if read_preferences(path) != data:
            raise OSError("无法确认已保存的设置。")
    return value


def request_clipboard_panel():
    """Send the same action as Super+V. Never read, copy or store clipboard text here."""
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if not runtime or not os.path.isabs(runtime):
        raise OSError("桌面会话不可用。")
    directory = Path(runtime) / "ming"
    for folder in (directory.parent, directory):
        info = folder.lstat()
        if folder.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise OSError("桌面会话目录不可用。")
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(b"clipboard-history\n")
            stream.close()
            os.replace(temporary, directory / "shell-request")
        finally:
            temporary.unlink(missing_ok=True)


def native_appearance():
    data = read_preferences(native_config("settings.json"))
    appearance = data.get("appearance", {})
    if not isinstance(appearance, dict):
        raise ValueError("无法读取桌面外观。")
    theme = data.get("appearance.theme", appearance.get("theme"))
    size = appearance.get("font_size", 14)
    return {"theme": theme if theme in ("light", "dark") else "system",
            "font_size": size if type(size) is int and 10 <= size <= 24 else 14,
            "wallpaper": data.get("appearance.wallpaper", appearance.get("wallpaper")),
            "wallpaper_fit": data.get("appearance.wallpaper_fit", appearance.get("wallpaper_fit", "cover"))}


def migrate_previous_wallpaper():
    """Called only in a migrated user's session. Never alter the fallback slot's files."""
    import stat
    uid = os.getuid()
    home = Path.home()
    path = native_config("settings.json")
    if (not uid or uid != os.geteuid() or home.stat().st_uid != uid or home.resolve() != home
            or path != home / ".config/ming/settings.json" or path.parent.resolve() != path.parent):
        return False

    def owned(item):
        info = item.lstat()
        return (stat.S_ISREG(info.st_mode) and info.st_uid == uid and info.st_nlink == 1
                and not info.st_mode & 0o022 and item.resolve(strict=True) == item)

    if path.exists() and not owned(path):
        return False
    data = read_preferences(path)
    appearance = data.get("appearance", {})
    if not isinstance(appearance, dict):
        return False
    module = native_page_module("ming_wallpaper27")
    if "appearance.wallpaper" in data or "wallpaper" in appearance:
        # RC3 kept an absolute path. Never replace an explicit choice with
        # a different, older wallpaper when the selected source is missing.
        value = data.get("appearance.wallpaper", appearance.get("wallpaper"))
        if not isinstance(value, str) or not value:
            return False
        source = Path(value)
        if (module.official(source) or source.parent == module.personal_dir()
                or not any(root in source.parents for root in (home, Path("/media"), Path("/run/media")))):
            return False
    else:
        # XFCE copied a selected file into this exact personal directory.
        legacy = path.with_name("appearance.json")
        if not legacy.exists() or not owned(legacy):
            return False
        previous = read_preferences(legacy)
        if previous.get("version") != 2 or not isinstance(previous.get("wallpaper"), str):
            return False
        source = Path(previous["wallpaper"])
        if (source.parent != home / ".local/share/backgrounds/ming-os"
                or source.stem != "custom-wallpaper"):
            return False
    if ".." in source.parts or not owned(source):
        return False
    imported = module.import_image(source)
    # Decode and sync the private PNG outside the settings lock. Compare
    # again under the same flock used by the picker, Shell and onboarding.
    save_preference(path, "appearance.wallpaper", imported, expected_settings=data)
    return True


def save_native_appearance(argument, value, fit=None, digest=None):
    if argument == "--wallpaper":
        module = native_page_module("ming_wallpaper27")
        value = module.import_image(value, digest)
        key = "appearance.wallpaper"
    elif argument == "--wallpaper-fit" and value in ("cover", "contain", "center"):
        key = "appearance.wallpaper_fit"
    elif argument == "--theme" and value in APPEARANCE_THEMES:
        key, value = "appearance.theme", "auto" if value == "system" else value
    elif argument == "--font-size" and 10 <= int(value) <= 24:
        key, value = "appearance.font_size", int(value)
    else:
        raise ValueError("不支持的外观选项。")
    save_preference(native_config("settings.json"), key, value, wallpaper_fit=fit)
    if argument == "--theme" and os.access("/usr/local/bin/ming-ime", os.X_OK):
        try:
            subprocess.Popen(["/usr/local/bin/ming-ime", "--sync-theme"],
                             stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        except OSError:
            pass
    return native_appearance()


def write_feedback_detail_log(text):
    try:
        os.makedirs(os.path.dirname(FEEDBACK_LOG), exist_ok=True)
        with open(FEEDBACK_LOG, "a", encoding="utf-8") as handle:
            handle.write(str(text).strip() + "\n")
        return FEEDBACK_LOG
    except OSError:
        return ""


def summarize_feedback_text(text, limit=220):
    raw = str(text or "操作未返回可读结果。").strip()
    if raw.startswith("{"):
        try:
            value = json.loads(raw)
        except (TypeError, ValueError):
            value = {}
        if isinstance(value, dict):
            raw = str(value.get("error") or value.get("message") or raw)
    raw = re.sub(r"\s+", " ", raw).strip()
    return raw if len(raw) <= limit else raw[:limit - 1].rstrip() + "…"


def audio_failure_summary(result, fallback=""):
    if isinstance(result, dict):
        error = result.get("error")
        action = result.get("action")
        if error:
            return summarize_feedback_text(error)
        if action == "no_internal_output":
            return "未检测到可用的内置扬声器输出，请刷新设备或检查 BIOS 声卡设置。"
    return summarize_feedback_text(fallback or "请检查声卡和输出设备。")


def discover_builtin_wallpapers(directory=WALLPAPER_DIR):
    """Return built-in wallpapers plus every supported image installed by the build."""
    wallpapers = dict(BUILTIN_WALLPAPERS)
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return wallpapers
    used_keys = set(wallpapers)
    for name in names:
        if not name.lower().endswith(WALLPAPER_IMAGE_SUFFIXES):
            continue
        path = os.path.join(directory, name)
        if not os.path.isfile(path):
            continue
        key = os.path.splitext(name)[0]
        if key.startswith("default-"):
            key = key[len("default-"):]
        key = key.replace("wallpaper-", "")
        if key in used_keys:
            continue
        base = key or os.path.splitext(name)[0]
        index = 2
        while key in used_keys:
            key = "%s-%d" % (base, index)
            index += 1
        wallpapers[key] = path
        used_keys.add(key)
    return wallpapers


def write_wifi_connect_event(event, network=None, reason_code="", detail=""):
    """Write privacy-safe Wi-Fi UI evidence without SSIDs or credentials."""
    network = network if isinstance(network, dict) else {}
    payload = {
        "schema": "ming.wifi-connect.ui.v1",
        "timestamp": int(time.time()),
        "event": str(event or "unknown")[:64],
        "reason_code": str(reason_code or "")[:96],
        "network_id": str(network.get("network_id") or "")[:64],
        "bssid": str(network.get("bssid") or "")[:32],
        "ifname": str(network.get("ifname") or "")[:32],
        "security": str(network.get("security") or "")[:64],
        "detail": re.sub(r"\s+", " ", str(detail or "")).strip()[:320],
    }
    try:
        directory = os.path.dirname(WIFI_CONNECT_LOG)
        os.makedirs(directory, mode=0o700, exist_ok=True)
        descriptor = os.open(
            WIFI_CONNECT_LOG, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(descriptor, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
        try:
            os.chmod(WIFI_CONNECT_LOG, 0o600)
        except OSError:
            pass
        return WIFI_CONNECT_LOG
    except OSError:
        return ""


def load_device_control():
    """Load the shared controller once; concurrent callers wait for completion."""
    global _DEVICE_CONTROL_MODULE, _DEVICE_CONTROL_LOADED, _DEVICE_CONTROL_LOADING
    with _DEVICE_CONTROL_CONDITION:
        if _DEVICE_CONTROL_LOADED:
            return _DEVICE_CONTROL_MODULE
        if _DEVICE_CONTROL_LOADING:
            while _DEVICE_CONTROL_LOADING:
                _DEVICE_CONTROL_CONDITION.wait()
            return _DEVICE_CONTROL_MODULE
        _DEVICE_CONTROL_LOADING = True

    module = None
    try:
        for path in DEVICE_CONTROL_PATHS:
            if not os.path.exists(path):
                continue
            try:
                spec = importlib.util.spec_from_file_location("ming_device_control", path)
                candidate = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(candidate)
                module = candidate
                break
            except Exception:
                continue
    finally:
        with _DEVICE_CONTROL_CONDITION:
            _DEVICE_CONTROL_MODULE = module
            _DEVICE_CONTROL_LOADED = True
            _DEVICE_CONTROL_LOADING = False
            _DEVICE_CONTROL_CONDITION.notify_all()
    return module


# 自绘轮廓图标，不依赖可选的桌面主题包。路径统一使用 24 × 24 视图框。
SETTINGS_GLYPHS = {
    "battery-good-symbolic": "M2 7H20V17H2ZM22 10V14M6 10V14M10 10V14M14 10V14",
    "clock-symbolic": "M22 12A10 10 0 1 1 2 12A10 10 0 1 1 22 12M12 6V12L16 15",
    "volume-speaker-symbolic": "M3 9H7L12 5V19L7 15H3ZM16 9Q19 12 16 15M19 6Q25 12 19 18",
    "view-grid-symbolic": "M3 10 12 3 21 10V21H15V14H9V21H3Z",
    "avatar-default-symbolic": "M16 7A4 4 0 1 1 8 7A4 4 0 1 1 16 7M4 21Q4 14 12 14T20 21",
    "security-high-symbolic": "M12 2 21 6V11Q21 18 12 22Q3 18 3 11V6ZM8 12 11 15 16 9",
    "network-wireless-symbolic": "M2 8Q12 0 22 8M5 12Q12 6 19 12M8 16Q12 12 16 16M12 20h.1",
    "drive-harddisk-symbolic": "M2 14 6 5H18L22 14V20H2ZM2 14H22M6 17h.1M10 17h.1",
    "preferences-desktop-theme-symbolic": "M12 2A10 10 0 1 0 12 22Q16 22 14 18Q12 14 17 14Q23 14 21 8Q19 2 12 2ZM7 9h.3M12 6h.3M17 9h.3M6 14h.3",
    "software-update-available-symbolic": "M3 11A9 9 0 0 1 19 6L21 8M21 3V8H16M21 13A9 9 0 0 1 5 18L3 16M3 21V16H8",
    "preferences-desktop-display-symbolic": "M2 4H22V17H2ZM12 17V21M8 21H16",
    "preferences-desktop-accessibility-symbolic": "M14 4A2 2 0 1 1 10 4A2 2 0 1 1 14 4M3 8Q12 11 21 8M12 10V14L7 22M12 14 17 22",
    "preferences-other-symbolic": "M3 5H21M3 12H21M3 19H21M8 3V7M16 10V14M10 17V21",
    "applications-system-symbolic": "M5 5H19V19H5ZM9 9H15V15H9ZM9 2V5M15 2V5M9 19V22M15 19V22M2 9H5M2 15H5M19 9H22M19 15H22",
    "view-refresh-symbolic": "M3 10A9 9 0 1 1 5 18M3 4V10H9M12 7V12L15 14",
    "changes-prevent-symbolic": "M5 10H19V21H5ZM8 10V7A4 4 0 0 1 16 7V10M12 15V16",
    "go-previous-symbolic": "M15 5 8 12 15 19",
    "go-next-symbolic": "M9 5 16 12 9 19",
}


def native_page_module(name):
    if name not in ("ming_levels27", "ming_datetime27", "ming_energy27",
                    "ming_compat_report27", "ming_dock_layout27", "ming_developer27", "ming_cursor27", "ming_wallpaper27"):
        raise ValueError("未知设置模块")
    path = Path(__file__).resolve().with_name(name + ".py")
    if not path.is_file():
        path = Path("/usr/local/lib/ming-os") / (name + ".py")
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def native_sound_module():
    for base in (Path(__file__).resolve().parents[1] / "desktop" / "shell",
                 Path("/usr/lib/ming-os"), Path("/usr/local/lib/ming-os")):
        if (base / "ming_shell" / "sounds27.py").is_file():
            if str(base) not in sys.path:
                sys.path.insert(0, str(base))
            from ming_shell import sounds27
            return sounds27
    return None


def settings_glyph(name, size=20, color="#286458"):
    from gi.repository import GdkPixbuf
    path = SETTINGS_GLYPHS[name]
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{size * 2}" height="{size * 2}" '
           f'viewBox="0 0 24 24"><path d="{path}" fill="none" stroke="{color}" '
           'stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round"/></svg>')
    try:
        loader = GdkPixbuf.PixbufLoader.new_with_type("svg")
        loader.write(svg.encode())
        loader.close()
        texture = Gdk.Texture.new_for_pixbuf(loader.get_pixbuf())
        image = Gtk.Image.new_from_paintable(texture)
    except GLib.Error:
        image = Gtk.Image.new_from_icon_name(name)
    image.set_pixel_size(size)
    image.set_valign(Gtk.Align.CENTER)
    return image


def responsive_window_size(preferred_width=1136, preferred_height=752):
    """Fit the initial window inside the first monitor with usable margins."""
    display = Gdk.Display.get_default()
    if not display:
        return preferred_width, preferred_height
    monitors = display.get_monitors()
    monitor = monitors.get_item(0) if monitors and monitors.get_n_items() else None
    if not monitor:
        return preferred_width, preferred_height
    geometry = monitor.get_geometry()
    return (
        max(320, min(preferred_width, geometry.width - (64 if geometry.width >= 900 else 20))),
        max(320, min(preferred_height, geometry.height - (108 if geometry.height >= 680 else 76))),
    )


def run(cmd, timeout=20):
    """运行命令，返回 (rc, stdout, stderr)。不抛异常。"""
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=timeout)
        return p.returncode, p.stdout.strip(), p.stderr.strip()
    except Exception as e:
        return 1, "", str(e)


def run_async(cmd, on_line=None, on_done=None):
    """后台运行命令，按行回调（GLib 主线程），结束回调 rc。"""
    def worker():
        rc = 1
        try:
            p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 universal_newlines=True, bufsize=1)
            for line in p.stdout:
                if on_line:
                    GLib.idle_add(on_line, line.rstrip())
            p.wait()
            rc = p.returncode
        except Exception as e:
            if on_line:
                GLib.idle_add(on_line, "错误: %s" % e)
        if on_done:
            GLib.idle_add(on_done, rc)
    threading.Thread(target=worker, daemon=True).start()


def run_hybrid_async(cmd, on_line, on_done):
    """Foreground download with a real process-group cancel handle."""
    lock = threading.Lock()
    cancelled = threading.Event()
    state = {"process": None}

    def interrupt():
        cancelled.set()
        with lock:
            process = state["process"]
            if process is not None and process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGINT)
                except ProcessLookupError:
                    pass

    def worker():
        rc = 1
        process = None
        try:
            with lock:
                if not cancelled.is_set():
                    process = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                               universal_newlines=True, bufsize=1, start_new_session=True)
                    state["process"] = process
            if process is not None:
                for line in process.stdout:
                    if not cancelled.is_set():
                        GLib.idle_add(on_line, line.rstrip())
                rc = process.wait()
        except OSError:
            GLib.idle_add(on_line, "无法启动下载。")
        finally:
            if process is not None and process.poll() is None:
                interrupt()
                process.wait()
            GLib.idle_add(on_done, 130 if cancelled.is_set() else rc)
    threading.Thread(target=worker, daemon=True).start()
    return interrupt


def run_capture_async(cmd, timeout=20, on_done=None):
    """Run a bounded command off the GTK thread and return all output on it."""
    def worker():
        result = run(cmd, timeout=timeout)
        if on_done:
            GLib.idle_add(on_done, *result)
    threading.Thread(target=worker, daemon=True).start()


def run_capture_stdin_async(cmd, input_text, timeout=20, on_done=None):
    """Run a command with sensitive input on stdin, never in argv or output."""
    def worker():
        try:
            process = subprocess.Popen(
                cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                universal_newlines=True)
            output, error = process.communicate(input_text, timeout=timeout)
            result = (process.returncode, output.strip(), error.strip())
        except subprocess.TimeoutExpired:
            process.kill()
            output, error = process.communicate()
            result = (1, output.strip(), error.strip() or "操作超时。")
        except Exception as exc:
            result = (1, "", str(exc))
        if on_done:
            GLib.idle_add(on_done, *result)
    threading.Thread(target=worker, daemon=True).start()


def validate_account_password(password):
    """Keep account-password input structurally safe before it reaches Polkit."""
    if not isinstance(password, str):
        return False, "密码格式无效。"
    try:
        encoded = password.encode("utf-8")
    except UnicodeEncodeError:
        return False, "密码包含无法保存的字符。"
    if not encoded:
        return False, "密码不能为空。"
    if len(encoded) > MAX_ACCOUNT_PASSWORD_BYTES:
        return False, "密码过长。"
    if any(character in password for character in ("\r", "\n", "\x00", ":")):
        return False, "密码不能包含换行、冒号或空字符。"
    return True, ""


def account_password_command(user, clear=False):
    command = ["pkexec", "/usr/local/sbin/ming-account-control"]
    command.append("clear-password" if clear else "set-password")
    command.extend(["--user", user])
    return command


def run_task_async(task, on_done=None):
    """Run a Python probe off the GTK thread and marshal its result to GTK."""
    def worker():
        try:
            value, error = task(), None
        except Exception as exc:
            value, error = None, str(exc)
        if on_done:
            GLib.idle_add(on_done, value, error)
    threading.Thread(target=worker, daemon=True).start()


def storage_partition_snapshot():
    """Read local disk state without mounting or changing storage."""
    rc, output, error = run(
        [STORAGE_STATUS_HELPER, "partitions", "--json"], timeout=5)
    try:
        payload = json.loads(output or "{}")
    except (TypeError, ValueError):
        return {"ok": False, "partitions": [], "error": error or "存储清单返回了无效数据。"}
    if not isinstance(payload, dict):
        return {"ok": False, "partitions": [], "error": "存储清单格式无效。"}
    if rc != 0 or not payload.get("ok"):
        payload.setdefault("error", error or "无法读取本机分区。")
    return payload


def offline_bundle_candidates():
    """Find visible, regular Ming OTA bundles without executing media content."""
    roots = [Path("/media") / USER, Path("/run/media") / USER, Path("/media"), Path("/run/media")]
    found = []
    for root in roots:
        if not root.is_dir():
            continue
        try:
            for path in root.rglob("*.ming-ota"):
                if path.is_file() and not path.is_symlink() and path not in found:
                    found.append(path)
        except OSError:
            continue
    return sorted(found, key=lambda item: str(item))


def offline_update_error(result, fallback=""):
    reasons = {
        "not_bundle": "请选择本地存储或 U 盘中的 .ming-ota 文件，不支持普通 ISO 或链接。",
        "signature_missing": "缺少官方签名或签名说明。",
        "signature_invalid": "官方签名验证失败。请重新获取对应版本的官方更新包。",
        "incompatible_base_version": "此包不适用于当前系统版本。",
        "version_not_forward": "目标版本不高于当前版本，已拒绝安装。",
        "unsafe_archive": "更新包结构异常，请重新获取官方更新包。",
        "payload_sha256_mismatch": "镜像内容与签名不符，已拒绝安装。",
        "payload_size_mismatch": "镜像长度不符，更新包可能未下载完整。",
        "insufficient_space": "系统暂存空间不足，请释放空间后重新选择更新包。",
        "bundle_changed": "验证后文件发生变化，请重新选择更新包。",
        "media_removed": "无法完整读取更新包，请检查 U 盘并重新选择。",
        "scan_failed": "无法读取或验证更新包，请检查文件和 U 盘连接。",
    }
    return reasons.get(result.get("reason"), fallback[-360:] or "无法验证更新包，请重新选择。")


def pointer_device_snapshot():
    rc, output, error = run(["xinput", "list", "--short"], timeout=5)
    if rc != 0:
        return {"ok": False, "devices": [], "error": error or output or "xinput 不可用"}
    devices = []
    for line in output.splitlines():
        match = re.search(r"(?:↳\s*)?(.*?)\s+id=(\d+)", line)
        if not match or "Virtual core" in match.group(1):
            continue
        device_id = match.group(2)
        prop_rc, props, prop_error = run(["xinput", "list-props", device_id], timeout=5)
        if prop_rc == 0 and "libinput" in props:
            devices.append({"id": device_id, "name": match.group(1).strip(), "properties": props})
        elif prop_error:
            error = prop_error
    return {"ok": bool(devices), "devices": devices,
            "error": "" if devices else (error or "未检测到 libinput 指针设备")}


def pointer_property_value(properties, setting):
    for name in LIBINPUT_PROPERTIES.get(setting, ()):
        match = re.search(r"(?m)^\s*%s\s*\([^)]*\):\s*([01])\s*$" % re.escape(name),
                          properties or "")
        if match:
            return int(match.group(1))
    return None


def set_pointer_property(device_id, setting, value):
    snapshot = pointer_device_snapshot()
    device = next((item for item in snapshot["devices"] if item["id"] == str(device_id)), None)
    if not device:
        return {"ok": False, "error": "指针设备已断开。"}
    name = next((candidate for candidate in LIBINPUT_PROPERTIES.get(setting, ())
                 if candidate in device["properties"]), None)
    if not name:
        return {"ok": False, "error": "设备不支持此设置。"}
    rc, output, error = run(
        ["xinput", "set-prop", str(device_id), name, str(int(value))], timeout=5)
    verify_rc, verify, verify_error = run(
        ["xinput", "list-props", str(device_id)], timeout=5)
    actual = pointer_property_value(verify, setting)
    return {"ok": rc == 0 and verify_rc == 0 and actual == int(value),
            "error": error or verify_error or output or (
                "写入后读回不一致。" if actual != int(value) else "")}


def read_text_file(path, fallback="未知"):
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            value = handle.read().strip()
            return value or fallback
    except OSError:
        return fallback


def compact_output(text, max_lines=8):
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    return " · ".join(lines[:max_lines]) if lines else "未检测到"


def pci_driver_summary(device_pattern):
    """Summarize lspci blocks, including each Kernel driver in use."""
    command = (
        "LC_ALL=C lspci -nnk | "
        "grep -A3 -Ei '%s' | sed '/^--$/d'" % device_pattern
    )
    _rc, output, _error = run(["bash", "-lc", command], timeout=6)
    return compact_output(output, max_lines=10)


def wifi_hardware_fingerprint(usb_root=Path("/sys/bus/usb/devices"),
                              net_root=Path("/sys/class/net"), *, allow_missing=False):
    """Read only enumeration names, USB devnum and driver bindings.

    No kernel module writes, radio mutations or address/SSID lookup; the
    fingerprint remains in memory. Unlike NetworkManager-only signals, this
    also notices a USB adapter for which no Wi-Fi interface was created.
    """
    try:
        usb = []
        for entry in usb_root.iterdir():
            number = entry / "devnum"
            driver = entry / "driver"
            usb.append((entry.name,
                        number.read_text().strip() if number.is_file() else "",
                        driver.readlink().name if driver.is_symlink() else ""))
        try:
            names = tuple(sorted(entry.name for entry in net_root.iterdir()))
        except FileNotFoundError:
            if not allow_missing:
                raise
            names = ()
        return (tuple(sorted(usb)), names)
    except OSError:
        # Hot-unplug during a read is not proof that all hardware vanished.
        return None


def bluetooth_hardware_fingerprint(usb_root=Path("/sys/bus/usb/devices"),
                                   hci_root=Path("/sys/class/bluetooth")):
    # The Bluetooth class directory may be absent before the first adapter.
    return wifi_hardware_fingerprint(usb_root, hci_root, allow_missing=True)


# Pinned identification records from the official Mercury UX3 V1.0 download.
# Identification is deliberately separate from firmware authorization,
# kernel signing/loading and actual radio compatibility.
UX3_OFFICIAL_LOCAL_FILES = {
    (1848751, "d5f702762ed0b6156d63ff9642b45811064627208d829aef1bb563320fb2d050"): "UX3 V1.0 官方 ZIP（20250118）",
    (599984, "07e5c1ee9279ed77c74dc8c68d6b53345ea646d6287193bb0b0b3bc4cf19bfaf"): "UX3 V1.0 官方 ZIP 内 DEB（1.1.0）",
}

def identify_local_ux3_driver(path):
    """Bounded, read-only identification of an explicitly selected local file.

    Never extract an archive, follow symlinks, run maintainer scripts, query
    network, change firmware, write a module or assume installation permission.
    """
    if not path:
        return {"identified": False, "reason": "请选择电脑或 U 盘上的本地文件。"}
    maximum = 4 * 1024 * 1024
    fd = None
    path_fd = None
    try:
        # O_PATH pins the selected inode without opening device nodes/FIFOs.
        # The Settings runtime is Linux; the fallback also checks the inode.
        flags = os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC
        if hasattr(os, "O_PATH"):
            path_fd = os.open(path, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC)
            before = os.fstat(path_fd)
            if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= maximum:
                return {"identified": False, "reason": "该文件不是普通文件，或大小不符合官方 UX3 驱动包。"}
            fd = os.open("/proc/self/fd/%d" % path_fd, flags)
        else:
            before = os.lstat(path)
            if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= maximum:
                return {"identified": False, "reason": "该文件不是普通文件，或大小不符合官方 UX3 驱动包。"}
            fd = os.open(path, flags | os.O_NOFOLLOW)
        first = os.fstat(fd)
        if ((first.st_dev, first.st_ino) != (before.st_dev, before.st_ino) or
                not stat.S_ISREG(first.st_mode) or not 0 < first.st_size <= maximum):
            return {"identified": False, "reason": "该文件不是普通文件，或大小不符合官方 UX3 驱动包。"}
        digest = hashlib.sha256()
        count = 0
        while count <= maximum:
            chunk = os.read(fd, min(65536, maximum + 1 - count))
            if not chunk:
                break
            digest.update(chunk)
            count += len(chunk)
        last = os.fstat(fd)
        if (count != first.st_size or count > maximum or
                (first.st_size, first.st_mtime_ns, first.st_ctime_ns)
                != (last.st_size, last.st_mtime_ns, last.st_ctime_ns)):
            return {"identified": False, "reason": "文件在读取过程中发生变化，请重新选择。"}
        known = UX3_OFFICIAL_LOCAL_FILES.get((count, digest.hexdigest()))
        if not known:
            return {"identified": False, "reason": "文件不匹配已审核的官方 UX3 V1.0 驱动包记录，可能是其他型号或版本。"}
        return {"identified": True, "reason": known,
                "installation_enabled": False,
                "reason_installation_held": "厂商旧包尚未通过当前内核、模块签名及网卡实机验证。"}
    except (OSError, TypeError, ValueError):
        return {"identified": False, "reason": "无法安全读取所选本地文件。"}
    finally:
        if fd is not None:
            os.close(fd)
        if path_fd is not None:
            os.close(path_fd)


def wifi_diagnostic_snapshot():
    """Use shared lspci/lsusb USB, rfkill and 缺少固件 classification."""
    module = load_device_control()
    if not module:
        return {
            "state": "diagnostic_unavailable",
            "present": False,
            "available": False,
            "title": "暂时无法确认无线硬件",
            "detail": "无线诊断组件不可用；请稍后刷新状态。",
        }
    snapshot = {"wifi": module.DeviceController().wifi_status()}
    wifi = dict(snapshot["wifi"])
    rc, radio, _error = run(["env", "LC_ALL=C", "nmcli", "radio", "wifi"], timeout=6)
    wifi["radio"] = radio if rc == 0 and radio in ("enabled", "disabled") else None
    wifi.setdefault("state", "diagnostic_unavailable")
    wifi.setdefault("present", False)
    wifi.setdefault("available", False)
    return wifi


def parse_wifi_scan_output(output):
    seen = set()
    rows = []
    for line in (output or "").splitlines():
        parts = line.rsplit(":", 1)
        ssid = parts[0].replace("\\:", ":").strip()
        if not ssid or ssid in seen:
            continue
        seen.add(ssid)
        signal = parts[1].strip() if len(parts) > 1 else "?"
        rows.append((ssid, signal))
    return rows


def wifi_scan_snapshot():
    """Return DeviceController's lossless, structured Wi-Fi scan results."""
    module = load_device_control()
    if not module:
        return {
            "ok": False,
            "state": "diagnostic_unavailable",
            "error": "无线诊断组件不可用，无法扫描网络。",
            "networks": [],
        }
    controller = module.DeviceController()
    return controller.wifi_scan()


def device_control_cli_command(*args):
    installed = "/usr/local/bin/ming-device-control"
    if os.path.isfile(installed):
        return [installed] + list(args)
    local = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ming-device-control.py")
    return [sys.executable, local] + list(args)


def audio_session_cli_command(*args):
    """Use the installed helper when available, with a source-tree fallback."""
    installed = "/usr/local/bin/ming-audio-session"
    if os.path.isfile(installed):
        return [installed] + list(args)
    local = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ming-audio-session.py")
    return [sys.executable, local] + list(args)


def audio_output_label(device):
    """Return a stable user-facing name instead of a PulseAudio sink identifier."""
    kind = str((device or {}).get("kind") or "").lower()
    labels = {
        "internal": "主板模拟输出（内置扬声器，例如 ALC887）",
        "hdmi": "HDMI / 显卡音频",
        "bluetooth": "蓝牙音频",
        "usb": "USB 音频设备",
    }
    label = labels.get(kind, "其他音频输出")
    identifier = str((device or {}).get("id") or "")
    # Multiple HDMI or USB sinks are common.  Show a short non-technical suffix
    # only when it helps distinguish them, never expose the full implementation id.
    suffix = identifier.rsplit(".", 1)[-1].replace("-", " ").strip()
    if suffix and suffix.lower() not in {"stereo", "analog stereo"}:
        return "%s · %s" % (label, suffix[:24])
    return label


def wifi_connect_command(network_id, ifname, with_secret=False):
    command = device_control_cli_command(
        "wifi-connect", "--network-id", network_id, "--ifname", ifname)
    if with_secret:
        command.append("--password-stdin")
    return command


def ethernet_status_snapshot(probe_internet=False):
    command = device_control_cli_command("ethernet-status", "--json")
    if not probe_internet:
        command.append("--no-internet-probe")
    rc, output, error = run(command, timeout=90 if probe_internet else 30)
    if rc == 0:
        try:
            snapshot = json.loads(output)
            if isinstance(snapshot, dict) and isinstance(snapshot.get("devices"), list):
                return snapshot
        except (TypeError, ValueError):
            pass
    if probe_internet:
        snapshot = ethernet_status_snapshot()
        if snapshot.get("ok"):
            snapshot["internet_probe_error"] = "互联网验证失败或超时；已重新读取本地网络状态。"
        return snapshot
    return {"ok": False, "state": "diagnostic_unavailable", "devices": [],
            "reason_code": "E_ETHERNET_STATUS_FAILED" if rc else "E_ETHERNET_STATUS_JSON",
            "reason_text": (error or output or "有线网络状态读取失败。") if rc
                           else "有线网络状态返回了无效数据。"}


def bluetooth_status_snapshot():
    module = load_device_control()
    if not module:
        return {
            "state": "diagnostic_unavailable",
            "title": "蓝牙诊断不可用",
            "detail": "蓝牙诊断组件不可用，无法确认硬件状态。",
            "hardware": [], "modules": [],
            "service": {"active": False, "enabled": False},
            "rfkill": {"soft_blocked": False, "hard_blocked": False},
            "controller": {"present": False, "powered": False, "id": "", "model": ""},
        }
    controller = module.DeviceController()
    status = controller.bluetooth_status()
    if status.get("state") == "ready" and status["controller"].get("count", 1) == 1:
        status["paired"] = controller.paired_bluetooth_devices()
    return status


def bluetooth_repair_allowed(status):
    """The privileged repair may only clear a soft radio block or start BlueZ."""
    if not isinstance(status, dict) or not isinstance(status.get("rfkill"), dict):
        return False
    state = status.get("state")
    if status["rfkill"].get("hard_blocked") or status["rfkill"].get("partially_blocked"):
        return False
    if state == "service_stopped":
        return True
    rfkill = (status or {}).get("rfkill") or {}
    return bool(
        state == "rfkill_blocked"
        and rfkill.get("soft_blocked")
        and not rfkill.get("hard_blocked"))


def audio_status_snapshot():
    module = load_device_control()
    if not module:
        return {"available": False, "call_ready": False,
                "error": "声音诊断组件不可用。"}
    controller = module.DeviceController()
    return controller.audio_status()


def audio_repair_call_snapshot():
    module = load_device_control()
    if not module:
        return {"ok": False, "error": "声音修复组件不可用。", "status": audio_status_snapshot()}
    controller = module.DeviceController()
    return controller.audio_repair_call()


def audio_test_input_snapshot():
    module = load_device_control()
    if not module:
        return {"ok": False, "seconds": 3,
                "error": "麦克风测试组件不可用。", "status": audio_status_snapshot()}
    controller = module.DeviceController()
    return controller.audio_test_input()


def boot_path_hint(firmware=Path("/sys/firmware"), cmdline=Path("/proc/cmdline")):
    """Read the current path only. Never export firmware contents or change boot policy."""
    try:
        if "boot=live" in cmdline.read_text().split():
            return "当前从安装介质启动。请进入已安装的系统后检查默认启动顺序。"
        if not firmware.is_dir():
            return "当前环境无法确认固件启动方式。"
        efi = firmware / "efi"
        if not efi.is_dir():
            return "未检测到 UEFI 接口。传统 BIOS 通常按硬盘顺序启动，系统无法读取固件中的硬盘优先级。"
        def values(name):
            var = efi / "efivars" / (name + "-8be4df61-93ca-11d2-aa0d-00e098032b8c")
            with var.open("rb") as stream:
                data = stream.read(4101)[4:]
            if not 2 <= len(data) <= 4096 or len(data) % 2:
                raise ValueError("invalid EFI variable")
            return [int.from_bytes(data[i:i+2], "little") for i in range(0, len(data), 2)]
        current, = values("BootCurrent")
        order = values("BootOrder")
        if current != order[0]:
            return "UEFI 本次启动项与列表首项不同。若只有手动选择才能进入系统，请核对默认启动项。"
        return "UEFI 本次启动项排在启动列表首位。此结果不保证下次一定能启动。"
    except (OSError, ValueError):
        return "无法读出固件启动顺序。可在设备的启动菜单中查看。"


def hardware_status_snapshot():
    """Read only the structured card contract, never scrape raw PCI logs in the UI."""
    rc, output, error = run(
        ["ming-hardware-status", "status", "--json"], timeout=30)
    broadcom = read_broadcom_status_snapshot()
    if rc != 0:
        return {
            "ok": False, "error": error or output or "硬件状态工具未返回结果。",
            "devices": {}, "broadcom": broadcom,
        }
    try:
        result = json.loads(output)
    except (TypeError, ValueError):
        return {
            "ok": False, "error": "硬件状态工具返回了无效数据。",
            "devices": {}, "broadcom": broadcom,
        }
    devices = result.get("devices") if isinstance(result, dict) else None
    if not isinstance(devices, dict):
        return {
            "ok": False, "error": "硬件状态中缺少设备卡片。",
            "devices": {}, "broadcom": broadcom,
        }
    return {"ok": True, "error": "", "devices": devices, "broadcom": broadcom}


def hardware_export_snapshot():
    rc, output, error = run(["ming-hardware-status", "export"], timeout=35)
    if rc != 0 or not output:
        return {"ok": False, "error": error or output or "无法导出硬件诊断。", "content": ""}
    return {"ok": True, "error": "", "content": output}


def time_sync_snapshot():
    """Return the time helper's structured state without changing timezone."""
    rc, output, error = run([TIME_SYNC_HELPER, "status", "--json"], timeout=12)
    if rc != 0:
        return {"state": "failed", "error": error or output or "校时服务没有返回状态。"}
    try:
        status = json.loads(output)
    except (TypeError, ValueError):
        return {"state": "failed", "error": "校时服务返回了无效状态。"}
    if not isinstance(status, dict):
        return {"state": "failed", "error": "校时服务返回了无效状态。"}
    state = status.get("state")
    legacy_states = {
        "synchronized": "synced",
        "waiting": "waiting_network",
        "error": "failed",
    }
    status["state"] = legacy_states.get(state, state)
    if status["state"] not in {
            "synced", "waiting_network", "service_inactive",
            "dbus_unavailable", "failed", "manual", "unsupported", "checking", "waiting_server"}:
        status["state"] = "failed"
        status.setdefault("error", "校时服务返回了未知状态。")
    return status


def display_status_snapshot():
    """Read the display helper's structured xrandr snapshot without GTK work."""
    rc, output, error = run([DISPLAY_CONTROL_HELPER, "status", "--json"], timeout=10)
    if rc != 0:
        return {"ok": False, "error": error or output or "无法读取当前显示器状态。", "outputs": []}
    try:
        status = json.loads(output)
    except (TypeError, ValueError):
        return {"ok": False, "error": "显示服务返回了无效数据。", "outputs": []}
    if not isinstance(status, dict) or not isinstance(status.get("outputs"), list):
        return {"ok": False, "error": "显示服务没有返回显示器列表。", "outputs": []}
    return status


def display_mode_label(mode, rate):
    """Keep resolution wording independent from interface-scale percentages."""
    match = re.fullmatch(r"([1-9][0-9]{1,4})x([1-9][0-9]{1,4})", str(mode))
    try:
        hz = ("%.3f" % float(rate)).rstrip("0").rstrip(".")
    except (TypeError, ValueError):
        hz = str(rate)
    if not match:
        return "%s · %s Hz" % (mode, hz)
    return "%s × %s · %s Hz" % (match.group(1), match.group(2), hz)


def load_scale_preference():
    try:
        with open(SCALE_PREFERENCE_PATH, encoding="utf-8") as handle:
            value = json.load(handle).get("percent")
        return value if value in {100, 125, 150, 175, 200} else None
    except (OSError, ValueError, AttributeError):
        return None


def save_scale_preference(percent):
    directory = os.path.dirname(SCALE_PREFERENCE_PATH)
    os.makedirs(directory, exist_ok=True)
    temporary = SCALE_PREFERENCE_PATH + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump({"percent": percent}, handle, ensure_ascii=False)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, SCALE_PREFERENCE_PATH)


class GenerationState:
    """Reject results from superseded probes or a closed settings window."""
    def __init__(self):
        self.generation = 0
        self.active = True

    def begin(self):
        self.generation += 1
        return self.generation

    def accept(self, generation):
        return self.active and generation == self.generation

    def invalidate(self):
        self.active = False
        self.generation += 1


class PointerMutationSerial:
    def __init__(self):
        self.lock = threading.Lock()
        self.states = {}

    def begin(self, key):
        with self.lock:
            generation, mutation_lock = self.states.get(key, (0, threading.Lock()))
            self.states[key] = (generation + 1, mutation_lock)
            return generation + 1

    def apply(self, key, generation, operation):
        with self.lock:
            _current, mutation_lock = self.states.setdefault(key, (0, threading.Lock()))
        with mutation_lock:
            with self.lock:
                current, _lock = self.states[key]
                if generation != current:
                    return None
            return operation()


def read_broadcom_status_snapshot():
    manager = "/usr/local/sbin/ming-broadcom-driver"
    if not os.access(manager, os.X_OK):
        return {"action": "error", "error": "未安装此驱动管理组件。"}
    rc, output, error = run([manager, "status", "--json"], timeout=8)
    if rc != 0:
        return {"action": "error", "model": "", "error": error or output}
    try:
        return json.loads(output)
    except (TypeError, ValueError):
        return {"action": "error", "model": "", "error": "驱动检测返回了无效数据"}


def hardware_probe_snapshot():
    _cpu_rc, cpu, _cpu_error = run(
        ["bash", "-lc", "awk -F: '/model name/{gsub(/^[ \\t]+/,\"\",$2); print $2; exit}' /proc/cpuinfo"],
        timeout=5)
    _flags_rc, flags, _flags_error = run(
        ["bash", "-lc", "lscpu | awk -F: '/Flags|标志/ {print $2; exit}'"], timeout=8)
    avx2 = "未检测到 AVX2，Ming OS r4 会按老 CPU 兼容路径运行。"
    if " avx2 " in (" " + flags + " "):
        avx2 = "检测到 AVX2；系统仍按 Debian amd64 基线运行。"
    vendor = read_text_file("/sys/class/dmi/id/sys_vendor")
    product = read_text_file("/sys/class/dmi/id/product_name")
    product_version = read_text_file("/sys/class/dmi/id/product_version", "")
    _kernel_rc, kernel, _kernel_error = run(["uname", "-r"], timeout=4)
    platform = " ".join(part for part in [vendor, product, product_version] if part)
    return {
        "cpu": "%s · %s" % (cpu or "型号未知", avx2),
        "platform": "%s · Linux %s" % (platform or "设备平台未知", kernel or "未知"),
        "audio": pci_driver_summary("Audio device|Multimedia audio controller"),
        "network": pci_driver_summary(
            "Network controller|Wireless controller|Ethernet controller|802\\.11"),
        "graphics": pci_driver_summary(
            "VGA compatible controller|3D controller|Display controller"),
        "broadcom": read_broadcom_status_snapshot(),
    }


PAGE_ALIASES = {
    "home": "常用操作",
    "security": "安全",
    "privacy": "安全",
    "search": "安全",
    "clipboard": "安全",
    "backup": "系统还原",
    "sound": "声音与亮度",
    "audio": "声音与亮度",
    "levels": "声音与亮度",
    "brightness": "声音与亮度",
    "time": "日期与时间",
    "datetime": "日期与时间",
    "energy": "电源与电池",
    "battery": "电源与电池",
    "power": "电源与电池",
    "ime": "高级设置",
    "account": "Ming 账户",
    "账户": "Ming 账户",
    "network": "网络与蓝牙",
    "storage": "存储",
    "appearance": "外观与指针",
    "update": "系统更新",
    "display": "显示与无障碍",
    "care": "关怀模式",
    "advanced": "高级设置",
    "hardware": "硬件与诊断",
    "restore": "系统还原",
}


class WifiPasswordEditor:
    """One short-lived editor, inserted directly below the selected access point."""
    def __init__(self, button, entry, submit, cancel):
        self.button = button
        self.entry = entry
        self.header = button.get_ancestor(Adw.ActionRow)
        self.row = Gtk.ListBoxRow(activatable=False, selectable=False)
        self.row.add_css_class("ming-wifi-expanded")
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        content.add_css_class("ming-wifi-editor")
        self.row.set_child(content)
        actions = Gtk.Box(spacing=8)
        entry.set_hexpand(True)
        actions.append(entry)
        if TOUCH:
            actions.append(TOUCH.keyboard(entry))
        self.submit_button = Gtk.Button(label="连接")
        self.submit_button.add_css_class("suggested-action")
        self.cancel_button = Gtk.Button(label="取消")
        actions.append(self.submit_button)
        actions.append(self.cancel_button)
        content.append(actions)
        self.message = Gtk.Label(xalign=0, wrap=True, visible=False)
        self.message.add_css_class("error")
        content.append(self.message)
        # wifi-connect does not accept an autoconnect flag. Only the saved
        # NetworkManager profile can change that policy.
        hint = Gtk.Label(label="可在“管理已保存的网络”中设置自动连接。", xalign=0, wrap=True)
        hint.add_css_class("dim-label")
        hint.add_css_class("caption")
        content.append(hint)
        self.submit_button.connect("clicked", submit)
        entry.connect("activate", submit)
        self.cancel_button.connect("clicked", cancel)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", lambda _keys, key, _code, _mods:
                     cancel(None) if key == Gdk.KEY_Escape else False)
        self.row.add_controller(keys)

    def set_busy(self, busy):
        self.row.set_sensitive(not busy)
        self.submit_button.set_label("正在连接…" if busy else "连接")
        self.message.set_visible(False)

    def show_error(self, text):
        self.set_busy(False)
        self.message.set_text(text)
        self.message.set_visible(True)
        self.submit_button.set_label("重试")
        self.entry.grab_focus()


def _nav_scroll_target(value, lower, upper, page, top, height):
    """top is relative to the visible viewport, including the list's own CSS margins."""
    if min(page, height) <= 0:
        return value
    inset = min(10, max(0, (page - height) / 2))
    if top < inset or height >= page:
        delta = top - inset
    elif top + height > page - inset:
        delta = top + height - page + inset
    else:
        delta = 0
    return max(lower, min(value + delta, max(lower, upper - page)))


class MingSettings(Adw.ApplicationWindow):
    def __init__(self, app, initial_page=None):
        super().__init__(application=app, title="Ming 设置")
        window_width, window_height = responsive_window_size()
        self.set_default_size(window_width, window_height)
        self.set_size_request(350, 310)
        self.set_icon_name("ming-settings")
        self._scale_factor_ui = 1.0
        self._sidebar_label_width = 0
        self._restore_focus = None
        self._search_on_resize = None
        self._width_listener = None
        self._active_title = None
        self._breakpoints = []
        self.add_css_class("ming-settings-window")
        if os.environ.get("MING_LOW_RESOURCE") == "1":
            self.add_css_class("ming-low-resource")
        if os.environ.get("MING_REDUCED_MOTION") == "1":
            self.add_css_class("ming-reduced-motion")
        self.backend_timers = {}
        self.native_shell = os.path.isfile("/usr/bin/ming-shell")
        self.touch = TOUCH
        self.page_built = set()
        self.page_builders = {}
        self.nav_rows = {}
        self.hardware_probe_state = GenerationState()
        self.radio_session = GenerationState()
        self.sleep_subscription = None
        self.radio_subscriptions = []
        self.radio_dirty = {"wifi": False, "bluetooth": False, "ethernet": False}
        self.radio_sleeping = False
        self.wifi_hotplug_timer = None
        self.saved_wifi_window = None
        self.wifi_connect_dialog = None
        self.bt_busy = False
        self.wifi_toggle_busy = False
        self.wifi_probe_state = GenerationState()
        self.wifi_connect_state = GenerationState()
        self.wifi_editor = None
        self.wifi_connect_busy = False
        self.ethernet_probe_state = GenerationState()
        self.ethernet_busy = False
        self.bluetooth_probe_state = GenerationState()
        self.audio_probe_state = GenerationState()
        self.playback_audio_probe_state = GenerationState()
        self.time_sync_probe_state = GenerationState()
        self.pointer_probe_state = GenerationState()
        self.pointer_mutations = PointerMutationSerial()
        self.connect("close-request", self.on_close_request)
        self.install_css()
        if self.native_shell:
            try:
                appearance = read_preferences(native_config("settings.json")).get("appearance", {})
                if isinstance(appearance, dict) and (appearance.get("glass") == "solid"
                        or appearance.get("transparency") is False):
                    self.add_css_class("ming-solid")
            except (OSError, ValueError):
                pass
        self._controls_provider = None
        self._contrast_listener = None
        self._cursor_job = 0
        if self.native_shell:
            self._sync_window_controls()
            self._contrast_listener = self.style_manager.connect("notify::high-contrast", self._sync_window_controls)
        self.apply_settings_theme("system")
        self._dark_listener = self.style_manager.connect(
            "notify::dark", lambda *_: self.apply_settings_theme("system"))

        # Adw.NavigationSplitView：左导航 + 右内容（Android 风格单窗口）
        self.split = Adw.NavigationSplitView()
        self.split.set_sidebar_width_unit(Adw.LengthUnit.PX)
        self.split.set_min_sidebar_width(196)
        self.split.set_max_sidebar_width(221)
        self.split.set_hexpand(True)
        self.split.set_vexpand(True)
        self.set_content(self.split)
        self.split.connect("notify::show-content", self._pane_changed)
        self.connect("realize", self._track_allocation)
        self.connect("unrealize", self._stop_tracking)

        # 左侧：分类列表
        sidebar_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        sidebar_box.add_css_class("ming-settings-sidebar")
        sb_header = Adw.HeaderBar()
        sb_header.set_title_widget(Gtk.Box())
        brand = Gtk.Box(spacing=12)
        brand.add_css_class("ming-settings-brand")
        logo_file = Path("/usr/share/icons/hicolor/scalable/apps/ming-settings.svg")
        if not logo_file.is_file():
            logo_file = Path(__file__).resolve().parent.parent / "desktop/shell/ming_shell/art27/app-settings.svg"
        logo = Gtk.Image.new_from_file(str(logo_file)) if logo_file.is_file() else Gtk.Image.new_from_icon_name("ming-settings")
        logo.set_pixel_size(34)
        brand.append(logo)
        brand.append(Gtk.Label(label="设置中心"))
        sb_header.pack_start(brand)
        sidebar_box.append(sb_header)

        self.nav_list = Gtk.ListBox()
        self.nav_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.nav_list.add_css_class("navigation-sidebar")
        # GtkListBox may move selection while GTK reparents the panes. A cursor
        # change is not a request to build a page or modify navigation history.
        self.nav_list.set_activate_on_single_click(True)
        self.nav_list.connect("row-activated", self.on_nav_selected)
        self.nav_list.set_size_request(190, -1)
        self.nav_list.set_vexpand(True)
        self.nav_scroll = nav_scroll = Gtk.ScrolledWindow(vexpand=True)
        nav_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        nav_scroll.set_child(self.nav_list)
        self._nav_reveal = None
        nav_scroll.connect("map", self._restore_selection)
        nav_scroll.get_vadjustment().connect("changed", self._queue_nav_reveal)
        sidebar_box.append(nav_scroll)

        sidebar_page = Adw.NavigationPage(title="Ming 设置", child=sidebar_box)
        self.split.set_sidebar(sidebar_page)

        # 右侧内容容器
        self.content_stack = Gtk.Stack()
        # Page changes are deliberately instantaneous: this keeps the settings
        # hub responsive on older GPUs and avoids transition flicker in VMs.
        self.content_stack.set_transition_type(Gtk.StackTransitionType.NONE)
        self.content_stack.set_hhomogeneous(False)
        self.content_stack.set_vhomogeneous(False)
        self.content_stack.set_hexpand(True)
        self.content_stack.set_vexpand(True)
        content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        content_box.set_spacing(0)
        content_box.set_hexpand(True)
        content_box.set_vexpand(True)
        content_box.add_css_class("ming-settings-content")
        c_header = Adw.HeaderBar()
        c_header.set_title_widget(Gtk.Box())
        self.page_history = []
        self.page_index = -1
        self.history_buttons = []
        for step, glyph, text in ((-1, "go-previous-symbolic", "上一页"),
                                  (1, "go-next-symbolic", "下一页")):
            action = Gtk.Button(child=settings_glyph(glyph, 18), tooltip_text=text, valign=Gtk.Align.CENTER)
            action.connect("clicked", self.move_page, step)
            c_header.pack_start(action)
            self.history_buttons.append(action)
        self.search = Gtk.SearchEntry(placeholder_text="搜索设置", valign=Gtk.Align.CENTER)
        self.search.add_css_class("ming-settings-search")
        self.search.set_width_chars(1)
        self.search.set_max_width_chars(28)
        self.search.set_size_request(320, -1)
        self.search.connect("search-changed", self.filter_categories)
        self.search.connect("activate", self.open_search_result)
        c_header.pack_start(self.search)
        content_box.append(c_header)
        self.content_title = Gtk.Label(xalign=0)
        self.content_title.add_css_class("ming-page-heading")
        self.content_title.set_wrap(True)
        self.content_title.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        content_box.append(self.content_title)
        content_box.append(self.content_stack)
        content_page = Adw.NavigationPage(title="设置", child=content_box)
        self.split.set_content(content_page)

        # 注册分类页（图标, 标题, 构建函数）
        self.pages = [
            ("view-grid-symbolic", "常用操作", self.build_home),
            ("avatar-default-symbolic", "Ming 账户", self.build_account),
            ("security-high-symbolic", "安全", self.build_security),
            ("network-wireless-symbolic", "网络与蓝牙", self.build_network),
            ("drive-harddisk-symbolic", "存储", self.build_storage),
            ("preferences-desktop-theme-symbolic", "外观与指针", self.build_appearance_pointer),
            ("software-update-available-symbolic", "系统更新", self.build_update),
            ("preferences-desktop-display-symbolic", "显示与无障碍", self.build_display),
            ("preferences-desktop-accessibility-symbolic", "关怀模式", self.build_care),
            ("preferences-other-symbolic", "高级设置", self.build_advanced),
            ("applications-system-symbolic", "硬件与诊断", self.build_hardware),
            ("view-refresh-symbolic", "系统还原", self.build_restore),
        ]
        if self.native_shell:
            self.pages.extend([
                ("volume-speaker-symbolic", "声音与亮度", self.build_levels),
                ("clock-symbolic", "日期与时间", self.build_time),
                ("battery-good-symbolic", "电源与电池", self.build_energy),
            ])
        for icon, title, builder in self.pages:
            row = Gtk.ListBoxRow()
            row.add_css_class("ming-nav-row")
            hb = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            hb.set_margin_top(8); hb.set_margin_bottom(8)
            hb.set_margin_start(12); hb.set_margin_end(12)
            img = settings_glyph(icon)
            lbl = Gtk.Label(label=title, xalign=0, hexpand=True, wrap=True,
                            wrap_mode=Pango.WrapMode.WORD_CHAR)
            # Keep short Chinese endings (还原、亮度、账户…) together on
            # narrow displays. The label and its search text remain unchanged.
            if len(title) >= 4 and hasattr(Pango, "attr_allow_breaks_new"):
                attrs = Pango.AttrList()
                tail = Pango.attr_allow_breaks_new(False)
                tail.start_index = len(title[:-2].encode("utf-8"))
                attrs.insert(tail)
                lbl.set_attributes(attrs)
            lbl.add_css_class("ming-nav-label")
            hb.append(img); hb.append(lbl)
            row.set_child(hb)
            row.page_title = title
            self.nav_list.append(row)
            self.nav_rows[title] = row
            self.page_builders[title] = builder

        self._type_settings = self._type_listener = None
        if self.native_shell:
            source = Gio.SettingsSchemaSource.get_default()
            schema = source.lookup("org.gnome.desktop.interface", True) if source else None
            if schema and schema.has_key("text-scaling-factor"):
                self._type_settings = Gio.Settings.new_full(schema, None, None)
                self._type_listener = self._type_settings.connect(
                    "changed::text-scaling-factor", self._sync_type_size)
                self._sync_type_size()
        initial_title = PAGE_ALIASES.get(initial_page, initial_page)
        if not self.native_shell:
            initial_title = {"声音与亮度":"高级设置","日期与时间":"网络与蓝牙","电源与电池":"高级设置"}.get(initial_title, initial_title)
        initial_index = next(
            (index for index, (_icon, title, _builder) in enumerate(self.pages) if title == initial_title),
            0,
        )
        self.navigate_to_page(self.pages[initial_index][1])
        # The last matching breakpoint wins. Both narrow tiers must release
        # header space BEFORE Adw measures the split view for this allocation.
        for single in (False, True):
            bp = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 1px"))
            bp.add_setter(self.search, "width-request", 120 if single else 180)
            bp.add_setter(self.nav_list, "width-request", 170)
            for action in self.history_buttons:
                bp.add_setter(action, "visible", False)
            bp.connect("apply", self._cross_breakpoint, single, True)
            bp.connect("unapply", self._cross_breakpoint, single, False)
            self.add_breakpoint(bp)
            self._breakpoints.append(bp)
        self._update_thresholds()

    def install_css(self):
        self.style_manager = Adw.StyleManager.get_default()
        css = """
        window.ming-settings-window {
            background: __MING_CANVAS__;
            color: __MING_TEXT__;
            font-family: "Noto Sans CJK SC", sans-serif;
            font-size: 15px;
            font-weight: 400;
        }

        .ming-settings-window label {
            font-size: 15px;
            line-height: 1.35;
        }

        .ming-settings-window .title,
        .ming-settings-window .heading {
            font-weight: 600;
        }

        .ming-settings-sidebar {
            background: __MING_SURFACE_SUBTLE__;
            border-right: 1px solid alpha(__MING_ACCENT__, 0.08);
            min-width: 178px;
        }

        .ming-settings-content {
            background: __MING_SURFACE__;
            padding: 0 16px;
            color: #1c3533;
        }

        .ming-settings-window headerbar {
            background: transparent;
            border: none;
            box-shadow: none;
            min-height: 76px;
        }

        .ming-settings-window list.navigation-sidebar {
            background: transparent;
            margin: 12px;
        }

        .ming-settings-window row.ming-nav-row {
            border-radius: 12px;
            margin: 2px 0;
            min-height: 44px;
        }

        .ming-settings-window row.ming-nav-row:hover {
            background: alpha(__MING_ACCENT__, 0.06);
        }

        .ming-settings-window row.ming-nav-row:selected {
            background: #cdeae1;
            color: #08674f;
        }

        .ming-settings-window .ming-time-card {
            background: #dff3eb;
            color: #16584b; padding: 16px 22px; border-radius: 21px;
        }
        .ming-settings-window .ming-time-clock {
            font-size: 36px; font-weight: 600; font-feature-settings: "tnum";
        }
        .ming-settings-window row.ming-time-sync-ok {
            background: #DDF5EC;
            color: #123B35;
        }

        .ming-settings-window row.ming-time-sync-waiting {
            background: #FFF2CC;
            color: #4A3200;
        }

        .ming-settings-window row.ming-time-sync-error {
            background: #FFE1DF;
            color: #651E1E;
        }

        .ming-settings-window .ming-nav-label {
            font-weight: 500;
        }

        .ming-settings-window preferencespage,
        .ming-settings-window preferencesgroup > box,
        .ming-settings-window clamp {
            background: transparent;
        }

        .ming-settings-window preferencesgroup {
            margin-bottom: 8px;
        }

        .ming-settings-window preferencesgroup > box {
            background: __MING_SURFACE__;
            border-radius: 14px;
            border: 1px solid alpha(__MING_BORDER__, 0.82);
            padding: 8px;
        }

        .ming-settings-window button {
            border-radius: 10px;
            min-height: 40px;
            padding: 6px 12px;
        }

        .ming-settings-window button.suggested-action {
            background: __MING_ACCENT__;
            color: #FFFFFF;
        }

        .ming-settings-window button.suggested-action:hover {
            background: __MING_ACCENT_STRONG__;
        }

        .ming-settings-window button:focus-visible,
        .ming-settings-window entry:focus-visible,
        .ming-settings-window row:focus-visible {
            outline: 2px solid __MING_FOCUS__;
            outline-offset: 2px;
        }

        .ming-settings-window entry,
        .ming-settings-window passwordentry {
            background: __MING_SURFACE__;
            color: __MING_TEXT__;
            border-radius: 10px;
            min-height: 40px;
            padding: 6px 12px;
        }

        .ming-settings-window progressbar trough {
            min-height: 8px;
            border-radius: 999px;
            background: alpha(__MING_ACCENT__, 0.08);
        }

        .ming-settings-window progressbar progress {
            border-radius: 999px;
            background: __MING_ACCENT__;
        }

        .ming-settings-window label.dim-label {
            color: alpha(__MING_MUTED__, 0.82);
        }

        .ming-settings-window.ming-low-resource *,
        .ming-settings-window.ming-reduced-motion * {
            box-shadow: none;
            transition-duration: 0ms;
            animation-duration: 0ms;
        }

        .ming-settings-window.ming-settings-dark {
            background: #151A18;
            color: #E7EEE9;
        }

        .ming-settings-window.ming-settings-dark .ming-settings-sidebar {
            background: #1B211E;
            border-right-color: alpha(#9FE7D7, 0.12);
        }

        .ming-settings-window.ming-settings-dark .ming-settings-content {
            background: #151A18;
            color: #E7EEE9;
        }

        .ming-settings-window.ming-settings-dark headerbar {
            background: #1B211E;
            color: #E7EEE9;
            border-bottom-color: alpha(#9FE7D7, 0.10);
        }

        .ming-settings-window.ming-settings-dark preferencesgroup > box {
            background: #202824;
            color: #E7EEE9;
            border-color: alpha(#9FE7D7, 0.10);
        }

        .ming-settings-window.ming-settings-dark entry,
        .ming-settings-window.ming-settings-dark passwordentry {
            background: #202824;
            color: #E7EEE9;
        }

        .ming-settings-window.ming-settings-dark row.ming-nav-row:selected {
            background: alpha(#62C9B5, 0.16);
            color: #E7EEE9;
        }

        .ming-settings-window.ming-settings-dark label.dim-label {
            color: alpha(#E7EEE9, 0.68);
        }

        .ming-feedback-dialog {
            background: #10201D;
            color: #FFFFFF;
            border: 2px solid #FFFFFF;
        }

        .ming-feedback-dialog label,
        .ming-feedback-dialog .title,
        .ming-feedback-dialog .heading {
            color: #FFFFFF;
            opacity: 1;
        }

        .ming-feedback-dialog.feedback-info {
            background: #123B35;
            border-color: #7DE2D1;
        }

        .ming-feedback-dialog.feedback-warning {
            background: #5A2F00;
            border-color: #FFD166;
        }

        .ming-feedback-dialog.feedback-error {
            background: #651E1E;
            border-color: #FFB4AB;
        }

        .ming-settings-window .ming-settings-brand label {
            font-size: 20px;
            font-weight: 600;
        }
        .ming-settings-window .ming-settings-brand { margin-left: 16px; }
        .ming-settings-window .ming-settings-brand image { padding: 0; }
        .ming-settings-window:not(.ming-settings-dark):not(.ming-solid) .ming-settings-sidebar {
            background-image: linear-gradient(154deg, #ecf8f3, #dcf2e9 62%, #d4f0ee);
        }
        .ming-settings-window:not(.ming-settings-dark):not(.ming-solid) .ming-settings-content headerbar {
            background-image: linear-gradient(115deg, #f8fffb, #eefbf8 62%, #e4f7f7);
        }
        .ming-settings-window.ming-compact headerbar .ming-settings-search {
            min-width: 88px; padding: 0 8px; margin: 4px;
        }
        .ming-settings-window.ming-compact .ming-settings-sidebar { min-width: 0; }
        .ming-settings-window.ming-compact .ming-settings-brand { margin-left: 8px; }
        .ming-settings-window.ming-compact .ming-settings-brand label { font-size: 17px; }
        .ming-settings-window.ming-compact .ming-detail-page row { min-height: 56px; }
        .ming-settings-window.ming-compact .ming-detail-page row button { padding: 6px 8px; }
        .ming-settings-window .ming-dock-choices button:focus-visible {
            outline: 2px solid #007f70; outline-offset: -2px;
        }
        .ming-settings-window .ming-page-heading {
            margin: 0 18px 4px;
            font-size: 28px;
            font-weight: 600;
        }
        .ming-settings-window headerbar button {
            padding: 0 4px;
            min-width: 26px;
            min-height: 32px;
        }
        .ming-settings-window headerbar .ming-settings-search {
            border-radius: 15px;
            min-height: 40px;
            min-width: 170px;
            padding: 0 12px;
            margin: 6px 4px;
            border: 1px solid alpha(__MING_BORDER__, .80);
            background: #f1f5f4;
        }
        .ming-settings-window.ming-settings-dark headerbar .ming-settings-search {
            background: #1a3530;
        }
        .ming-settings-window headerbar .ming-settings-search:focus-within {
            outline: 2px solid alpha(__MING_FOCUS__, .35);
            outline-offset: 1px;
            border-color: __MING_FOCUS__;
        }
        .ming-settings-window .ming-settings-content .subtitle {
            color: #506b64;
            opacity: 1;
        }
        .ming-settings-window.ming-settings-dark .ming-settings-content .subtitle {
            color: #b5cec5;
        }
        .ming-settings-window .ming-wifi-header:disabled .title {
            color: #345951;
            opacity: 1;
        }
        .ming-settings-window.ming-settings-dark .ming-wifi-header:disabled .title {
            color: #d4e6dc;
        }
        .ming-settings-window .ming-network-tabs button {
            background: transparent;
            border-radius: 0;
            border: none;
            box-shadow: none;
            min-height: 38px;
            min-width: 72px;
            padding: 3px 4px;
            margin-right: 22px;
        }
        .ming-settings-window .ming-network-tabs button:checked {
            box-shadow: inset 0 -3px #118465;
            color: #087358;
        }
        .ming-settings-window .ming-wifi-group > box {
            padding: 0;
            border: none;
            background: transparent;
        }
        .ming-settings-window .ming-wifi-group list.boxed-list {
            border: 1px solid alpha(__MING_BORDER__, .85);
            box-shadow: none;
            border-radius: 17px;
        }
        .ming-settings-window .ming-wifi-group button {
            min-height: 32px;
            padding: 2px 12px;
        }
        .ming-settings-window .ming-wifi-group button.flat {
            color: #087358;
        }
        .ming-settings-window .ming-wifi-group .ming-signal button {
            min-width: 24px;
            padding: 0;
        }
        .ming-settings-window .ming-wifi-group .subtitle {
            font-size: 14px;
            font-weight: 400;
        }
        .ming-settings-window .ming-wifi-header {
            min-height: 90px;
            background: #e7f5ef;
            border-radius: 16px;
            padding: 0 20px;
        }
        .ming-settings-window .ming-wifi-header .title {
            font-size: 19px;
        }
        .ming-settings-window .ming-wifi-header switch:checked { background: #118465; }
        .ming-settings-window .ming-wifi-header image {
            background: #118465;
            padding: 12px;
            border-radius: 16px;
        }
        .ming-settings-window .ming-wifi-expanded { background: #f3f9f6; }
        .ming-settings-window .ming-wifi-editor {
            padding: 4px 20px 14px 56px;
        }
        .ming-settings-window .ming-wifi-editor button {
            min-width: 58px;
            min-height: 40px;
            background: #e5f2ee;
            color: #087358;
            font-weight: 600;
        }
        .ming-settings-window .ming-wifi-editor button.suggested-action {
            background: #087358;
            color: white;
        }
        .ming-settings-window .ming-wifi-editor button:hover {
            box-shadow: inset 0 0 0 2px alpha(__MING_ACCENT__, .4);
        }
        .ming-settings-window .ming-wifi-editor passwordentry {
            min-height: 40px;
            padding: 2px 12px;
            border: 1px solid #b9d3ca;
        }
        .ming-settings-window .ming-wifi-editor passwordentry:focus-within {
            border-color: #00876b;
            outline: 2px solid alpha(__MING_FOCUS__, .20);
            outline-offset: 1px;
        }
        .ming-settings-window .ming-wifi-editor .caption {
            opacity: 1;
            font-size: 13px;
        }
        .ming-settings-window.ming-compact .ming-settings-content { padding: 0; }
        .ming-settings-window.ming-compact headerbar { min-height: 56px; }
        .ming-settings-window.ming-compact .ming-page-heading { font-size: 22px; }
        .ming-settings-window.ming-compact .ming-network-tabs button {
            min-width: 60px;
            margin-right: 8px;
        }
        .ming-settings-window.ming-compact .ming-wifi-editor { padding: 4px 8px 12px; }
        .ming-settings-window.ming-compact .ming-wifi-editor button {
            min-width: 32px;
            padding: 2px 8px;
        }
        .ming-settings-window.ming-settings-dark .ming-wifi-header,
        .ming-settings-window.ming-settings-dark .ming-wifi-expanded {
            background: #213e36;
            color: #e7eee9;
        }
        .ming-settings-window.ming-settings-dark .ming-wifi-group button.flat,
        .ming-settings-window.ming-settings-dark .ming-network-tabs button:checked {
            color: #86debf;
        }

        window.ming-settings-window:not(.maximized):not(.fullscreen) { border-radius: 20px; }
        .ming-settings-window headerbar button:not(:hover):not(:active),
        .ming-settings-window windowcontrols button:not(:hover):not(:active) image {
            background: transparent;
            box-shadow: none;
        }
        .ming-settings-window row.ming-nav-row:selected .ming-nav-label { font-weight: 600; }
        .ming-settings-window switch:checked,
        .ming-settings-window scale highlight {
            background: #118465;
            border-color: #118465;
            color: white;
        }
        .ming-settings-window .ming-detail-page preferencesgroup > box {
            background: transparent;
            padding: 0;
            border: none;
        }
        .ming-settings-window .ming-detail-page list.boxed-list {
            background: #ffffff;
            color: #1c3533;
            border: 1px solid #d7e6df;
            border-radius: 16px;
            box-shadow: none;
        }
        .ming-settings-window .ming-detail-page button {
            border-radius: 12px;
            min-height: 32px;
            padding: 4px 12px;
        }
        .ming-settings-window .ming-detail-page button.suggested-action { background: #087358; }
        .ming-settings-window .ming-detail-page button.suggested-action:hover { background: #075c47; }
        .ming-settings-window .ming-detail-page button:not(.suggested-action),
        .ming-settings-window .ming-shortcut-icon {
            background: #e6f4ee;
            color: #08674f;
        }
        .ming-settings-window .ming-detail-page button:not(.suggested-action):hover {
            background: #d0ece2;
        }
        .ming-settings-window .ming-detail-page button:not(.suggested-action):active {
            background: #bfe4d7;
        }
        .ming-settings-window .ming-shortcut-icon {
            padding: 8px;
            border-radius: 11px;
        }
        .ming-settings-window .ming-detail-page .subtitle,
        .ming-settings-window .ming-level-note {
            font-size: 14px;
            font-weight: 400;
            color: #405f57;
            opacity: 1;
        }
        .ming-settings-window .ming-level-title { font-weight: 600; }
        .ming-settings-window .ming-level-value {
            font-feature-settings: "tnum";
            font-weight: 600;
            color: #08674f;
        }
        .ming-settings-window .ming-level-offline { color: #506861; }
        .ming-settings-window .ming-level-reason { color: #784916; }
        .ming-settings-window .ming-level-scale trough {
            min-height: 7px;
            background: #d8e8e2;
            border-radius: 8px;
        }
        .ming-settings-window .ming-level-scale slider {
            background: white;
            border: 1px solid #118465;
        }
        .ming-settings-window .ming-level-scale:disabled slider { border-color: #91a99f; }
        .ming-settings-window.ming-settings-dark .ming-nav-row image,
        .ming-settings-window.ming-settings-dark .ming-shortcut-icon,
        .ming-settings-window.ming-settings-dark headerbar button image {
            -gtk-icon-filter: brightness(2.3);
        }
        .ming-settings-window.ming-settings-dark .ming-detail-page list.boxed-list {
            background: #202c28;
            border-color: #364e45;
            color: #e7eee9;
        }
        .ming-settings-window.ming-settings-dark .ming-time-card,
        .ming-settings-window.ming-settings-dark row.ming-time-sync-ok,
        .ming-settings-window.ming-settings-dark .ming-shortcut-icon {
            background: #1d4036;
            color: #d6f7ec;
        }
        .ming-settings-window.ming-settings-dark row.ming-time-sync-waiting {
            background: #4d3920;
            color: #fff2cc;
        }
        .ming-settings-window.ming-settings-dark row.ming-time-sync-error {
            background: #502b2b;
            color: #ffe1df;
        }
        .ming-settings-window.ming-settings-dark .ming-detail-page button:not(.suggested-action) {
            background: #274c40;
            color: #a6f2d7;
        }
        .ming-settings-window.ming-settings-dark .ming-detail-page button:not(.suggested-action):hover {
            background: #346052;
        }
        .ming-settings-window.ming-settings-dark .ming-detail-page button:not(.suggested-action):active {
            background: #416d60;
        }
        .ming-settings-window.ming-settings-dark .ming-level-scale trough { background: #415950; }
        .ming-settings-window.ming-settings-dark .ming-level-scale highlight { background: #63d2ad; }
        .ming-settings-window.ming-settings-dark .ming-level-value { color: #91ebce; }
        .ming-settings-window.ming-settings-dark .ming-level-note,
        .ming-settings-window.ming-settings-dark .ming-level-offline { color: #c0dacf; }
        .ming-settings-window.ming-settings-dark .ming-level-reason { color: #ffd397; }

        .ming-wifi-password-dialog {
            background: #FFFFFF;
            color: #1B2320;
        }

        .ming-wifi-password-dialog passwordentry,
        .ming-wifi-password-dialog entry {
            background: #FFFFFF;
            color: #1B2320;
        }

        .ming-wifi-password-dialog-dark,
        .ming-wifi-password-dialog-dark passwordentry,
        .ming-wifi-password-dialog-dark entry {
            background: #202824;
            color: #E7EEE9;
        }
        """
        # Let text in flexible columns wrap, leaving the header and compact actions in place.
        for percent in (125, 150, 175, 200):
            scope = ".ming-settings-window.ming-type-%d" % percent
            css += f"""
            {scope} .ming-nav-label,
            {scope} .ming-detail-page row .title,
            {scope} .ming-level-title,
            {scope} .ming-level-value {{ font-size: {15 * percent / 100:g}px; }}
            {scope} .ming-level-note,
            {scope} .ming-detail-page row .subtitle {{ font-size: {14 * percent / 100:g}px; }}
            """
        for marker, token_name in (
            ("__MING_CANVAS__", "canvas"),
            ("__MING_SURFACE__", "surface"),
            ("__MING_SURFACE_SUBTLE__", "surface_subtle"),
            ("__MING_ACCENT__", "accent"),
            ("__MING_ACCENT_STRONG__", "accent_strong"),
            ("__MING_TEXT__", "text"),
            ("__MING_MUTED__", "muted"),
            ("__MING_BORDER__", "border"),
            ("__MING_FOCUS__", "focus"),
        ):
            css = css.replace(marker, TOKENS[token_name])
        css = css.encode("utf-8")
        provider = Gtk.CssProvider()
        provider.load_from_data(css)
        display = Gdk.Display.get_default()
        if display:
            Gtk.StyleContext.add_provider_for_display(
                display,
                provider,
                Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
            )

    def _sync_window_controls(self, *_args):
        display = Gdk.Display.get_default()
        if not display:
            return
        if self._controls_provider:
            Gtk.StyleContext.remove_provider_for_display(display,self._controls_provider)
            self._controls_provider = None
        try:
            config = read_preferences(native_config("settings.json"))
            care = config.get("care", {})
            if self.style_manager.get_high_contrast() or not isinstance(care, dict) or (
                    config.get("care.enabled",care.get("enabled")) is True
                    and config.get("care.contrast",care.get("contrast","high")) != "normal"):
                return
            path = Path("/usr/local/lib/ming-os/ming-cursors27/window-controls.css")
            if not path.is_file():
                return
            provider = Gtk.CssProvider()
            provider.load_from_path(str(path))
            Gtk.StyleContext.add_provider_for_display(display,provider,Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION+1)
            self._controls_provider = provider
        except (OSError,ValueError):
            return

    def _sync_cursor(self):
        self._cursor_job += 1
        generation = self._cursor_job
        module = native_page_module("ming_cursor27")
        def apply_now():
            return module.sync(read_preferences(native_config("settings.json")))
        def applied(value,error):
            if generation != self._cursor_job:
                return
            if error:
                self.toast("偏好已保存，本次会话未能确认指针变化。请查看主题是否可用。","warning")
                return
            settings = Gtk.Settings.get_default()
            if settings:
                settings.set_property("gtk-cursor-theme-name",value[0])
                settings.set_property("gtk-cursor-theme-size",value[1])
        run_task_async(apply_now,applied)

    def apply_settings_theme(self, theme):
        dark = theme == "dark"
        if theme == "system":
            dark = bool(self.style_manager.get_dark())
        if dark:
            self.add_css_class("ming-settings-dark")
        else:
            self.remove_css_class("ming-settings-dark")

    def _sync_type_size(self, *_args):
        scale = self._type_settings.get_double("text-scaling-factor") * 100
        steps = (100, 125, 150, 175, 200)
        nearest = min(steps, key=lambda step: abs(step - scale))
        for step in steps[1:]:
            toggle = self.add_css_class if step == nearest else self.remove_css_class
            toggle("ming-type-%d" % step)
        self._scale_factor_ui = nearest / 100
        self._update_thresholds()
        self._queue_nav_reveal()

    def on_nav_selected(self, listbox, row):
        if not row:
            return
        title = row.page_title
        self._active_title = title
        if not row.is_selected():
            listbox.select_row(row)
        if title not in self.page_built:
            placeholder = self.content_stack.get_child_by_name(title)
            try:
                page_widget = self.page_builders[title]()
            except Exception as exc:
                write_feedback_detail_log(
                    "settings page builder failed (%s): %s" % (title, exc))
                page_widget = self.build_page_error_placeholder(title)
            else:
                self.page_built.add(title)
            if placeholder:
                self.content_stack.remove(placeholder)
            self.content_stack.add_named(page_widget, title)
        self.content_stack.set_visible_child_name(title)
        self.content_title.set_text(title)
        if self.page_index < 0 or self.page_history[self.page_index] != title:
            self.page_history[self.page_index + 1:] = [title]
            self.page_index += 1
        self.history_buttons[0].set_sensitive(self.page_index > 0)
        self.history_buttons[1].set_sensitive(self.page_index + 1 < len(self.page_history))
        self.split.set_show_content(True)
        self._queue_nav_reveal()

    def _queue_nav_reveal(self, *_args):
        # Filtering and restoring the list may span more than one allocation.
        # Read the selected row again on each frame. Never take focus from search.
        if self._nav_reveal is not None:
            return
        ticks = 0

        def reveal(scroll, _clock):
            nonlocal ticks
            ticks += 1
            row = self.nav_list.get_selected_row()
            if row is not None and row.get_visible() and ticks <= 6:
                ok, area = row.compute_bounds(scroll)
                adj = scroll.get_vadjustment()
                if not ok or area.get_height() < 1 or adj.get_page_size() < 1:
                    return True
                target = _nav_scroll_target(adj.get_value(), adj.get_lower(), adj.get_upper(),
                                            adj.get_page_size(), area.get_y(), area.get_height())
                if abs(target - adj.get_value()) >= .5:
                    adj.set_value(target)
                    return True
                if ticks < 3:
                    return True
            self._nav_reveal = None
            return False

        self._nav_reveal = self.nav_scroll.add_tick_callback(reveal)

    def move_page(self, _button, step):
        index = self.page_index + step
        if 0 <= index < len(self.page_history):
            self.page_index = index
            self.search.set_text("")
            self.navigate_to_page(self.page_history[index])

    def filter_categories(self, entry):
        query = entry.get_text().strip().casefold()
        for title, row in self.nav_rows.items():
            terms = {
                "常用操作": "铭卫 电脑管家 体检 铭察 任务管理器 进程 无响应",
                "Ming 账户": "账号 登录 退出 密码 云服务 额度 授权 Scallion 拥有者 开发者模式 开发者工具 恢复",
                "安全": "隐私 剪贴板 剪切板 历史 近期 全局搜索 防火墙 远程 权限 录屏 麦克风 摄像头 定位 后台运行 沙盒",
                "网络与蓝牙": "无线 wifi wi-fi 有线 蓝牙 手机 互传 铭传",
                "电源与电池": "电池 电量 充电 电源模式 节能 续航 电池健康 均衡 性能 energy battery",
                "日期与时间": "时间同步 时间不准 时区 校时 时钟 NTP 自动 时间差 日期 双系统",
                "声音与亮度": "音量 音频 耳机 静音 亮度 外接屏 显示器 背光 DDC 喇叭",
                "存储": "空间 磁盘 容量 分区",
                "外观与指针": "壁纸 背景 主题 字体 深色 触控板 鼠标 Dock 任务栏 程序坞 悬停 放大 大小 透明度 青玉玻璃 三段式 一体式 经典式",
                "显示与无障碍": "缩放 屏幕 分辨率",
                "关怀模式": "读屏 对比度 动效 大字",
                "高级设置": "桌面轻量模式 老电脑 低内存 动效 省内存 麦克风 铭言 中州韵 拼音 输入法 合盖 电源 通知 免打扰 默认应用 启动项 软件源 镜像 兼容 Wine EXE MSI",
                "硬件与诊断": "驱动 修复 打印 扫描 反馈 兼容性报告 兼容报告",
                "系统还原": "备份 恢复 迁移 Windows 铭备",
            }.get(title, "")
            row.set_visible(query in (title + " " + terms).casefold())

    def open_search_result(self, entry):
        self.filter_categories(entry)
        match = next((title for title, row in self.nav_rows.items() if row.get_visible()), None)
        if match:
            entry.set_text("")
            self.filter_categories(entry)
            self.navigate_to_page(match)
        else:
            self.toast("没有匹配的设置分类。", "info")

    def build_page_error_placeholder(self, title):
        sc, box = self.page_scroller()
        status = Adw.StatusPage()
        status.set_icon_name("dialog-warning-symbolic")
        status.set_title("此设置页面暂时无法显示")
        status.set_description("%s 页面加载失败。请切换到其他页面后重试。" % title)
        box.append(status)
        return sc

    def _update_thresholds(self):
        # Use the widest localized label and the selected type size, not monitor DPI.
        widest = max((self.create_pango_layout(t).get_pixel_size()[0] for t in self.nav_rows), default=0)
        self._sidebar_label_width = round(widest * self._scale_factor_ui)
        sidebar, single, full = settings_thresholds(self._scale_factor_ui, self._sidebar_label_width)
        self.split.set_max_sidebar_width(sidebar)
        for bp, threshold in zip(self._breakpoints, (full, single)):
            bp.set_condition(Adw.BreakpointCondition.parse("max-width: %dpx" % (threshold - 1)))
        if self.get_realized():
            self.update_responsive_layout(self.get_surface())

    def _track_allocation(self, *_):
        surface = self.get_surface()
        handler = surface.connect("notify::width", self.update_responsive_layout)
        self._width_listener = (surface, handler)
        self.update_responsive_layout(surface)

    def _stop_tracking(self, *_):
        if self._width_listener is not None:
            surface, handler = self._width_listener
            surface.disconnect(handler)
            self._width_listener = None

    def update_responsive_layout(self, surface, *_):
        # The actual GDK surface follows interactive resizing. Budget extra
        # navigation space for large labels only when both panes fit.
        width = max(1, surface.get_width())
        focus = self.get_focus()
        if focus is not None and (focus == self.search or focus.is_ancestor(self.search)):
            self._search_on_resize = (self.search.get_text(), self.search.get_position(),
                                      self.search.get_selection_bounds())
        else:
            self._search_on_resize = None
        narrow, _, sidebar, _ = settings_measures(width, self._scale_factor_ui, self._sidebar_label_width)
        if not narrow:
            fraction = max(.25, min(.45, sidebar / width))
            if abs(self.split.get_sidebar_width_fraction() - fraction) > .001:
                self.split.set_sidebar_width_fraction(fraction)

    def _pane_changed(self, *_):
        # Returning from a detail page must highlight that page, even if GTK
        # gave focus to a neighbouring row when the list was hidden.
        if not self.split.get_show_content():
            self._restore_selection()

    def _restore_selection(self, *_):
        row = self.nav_rows.get(self._active_title)
        if row and row.get_visible():
            self.nav_list.select_row(row)
            self._queue_nav_reveal()

    def _cross_breakpoint(self, _bp, single, applying):
        (self.add_css_class if applying else self.remove_css_class)("ming-compact")
        if not single:
            return
        focus = self.get_focus()
        search = focus is not None and (focus == self.search or focus.is_ancestor(self.search))
        saved = self._search_on_resize
        self._search_on_resize = None
        if saved and saved[0] == self.search.get_text() and (focus is None or search):
            text, caret, selection = saved
            search = True
            focus = self.search
        else:
            text = self.search.get_text()
            caret = self.search.get_position() if search else None
            selection = self.search.get_selection_bounds() if search else ()
        if applying:
            self.split.set_show_content(True)
        # Run synchronously during the allocation. Waiting for an idle callback
        # leaves a wide two-pane minimum in effect for the first narrow frame.
        self.split.set_collapsed(applying)
        self._restore_selection()
        if self._restore_focus is not None:
            self.remove_tick_callback(self._restore_focus)
            self._restore_focus = None
        if focus is None or not (focus.is_ancestor(self.content_stack) or search):
            return
        title = self._active_title

        frames = 0

        def restore(_window, _clock):
            nonlocal frames
            frames += 1
            # The header is unparented while transitioning between panes.
            # Wait until it is mapped again, and let GTK finish its own
            # focus/selection change before restoring the user's insertion.
            if (title == self._active_title and frames < 6
                    and (frames < 2 or not focus.get_mapped())):
                return True
            self._restore_focus = None
            if title == self._active_title and focus.get_mapped() and focus.get_root() == self:
                if search and self.search.get_text() == text:
                    child = self.search.get_delegate()
                    if self.get_focus() not in (self.search, child):
                        self.search.grab_focus()
                    if selection and selection[0] != selection[-1]:
                        start, end = selection
                        self.search.select_region(end if start == caret else start, caret)
                    else:
                        self.search.select_region(caret, caret)
                        self.search.set_position(caret)
                elif not search and self.get_focus() != focus:
                    focus.grab_focus()
            return False

        self._restore_focus = self.add_tick_callback(restore)

    def navigate_to_page(self, title):
        """Open one existing settings page without duplicating its controls."""
        row = self.nav_rows.get(title)
        if row is None:
            self.toast("该设置页面暂不可用。", "warning")
            return
        self.on_nav_selected(self.nav_list, row)

    def on_close_request(self, _window):
        hybrid_cancel = getattr(self, "update_hybrid_cancel", None)
        if hybrid_cancel is not None:
            hybrid_cancel()
        if hasattr(self, "offline_generation"):
            self.offline_generation += 1
        if getattr(self, "offline_cancel", None) is not None:
            self.offline_cancel()
            self.offline_cancel = None
        if getattr(self, "offline_chooser", None) is not None:
            self.offline_chooser.destroy()
            self.offline_chooser = None
        developer = getattr(self, "developer_panel", None)
        if developer is not None:
            developer.shutdown()
        if self._restore_focus is not None:
            self.remove_tick_callback(self._restore_focus)
            self._restore_focus = None
        if self._nav_reveal is not None:
            self.nav_scroll.remove_tick_callback(self._nav_reveal)
            self._nav_reveal = None
        if getattr(self, "_contrast_listener", None) is not None:
            self.style_manager.disconnect(self._contrast_listener)
            self._contrast_listener = None
        if getattr(self, "_controls_provider", None) and Gdk.Display.get_default():
            Gtk.StyleContext.remove_provider_for_display(Gdk.Display.get_default(), self._controls_provider)
            self._controls_provider = None
        if self._dark_listener is not None:
            self.style_manager.disconnect(self._dark_listener)
            self._dark_listener = None
        if self._type_listener is not None:
            self._type_settings.disconnect(self._type_listener)
            self._type_listener = None
        self.hardware_probe_state.invalidate()
        self.radio_session.invalidate()
        if self.wifi_hotplug_timer:
            GLib.source_remove(self.wifi_hotplug_timer)
            self.wifi_hotplug_timer = None
        if self.sleep_subscription:
            bus, subscription = self.sleep_subscription
            bus.signal_unsubscribe(subscription)
            for subscription in self.radio_subscriptions:
                bus.signal_unsubscribe(subscription)
            self.radio_subscriptions.clear()
            self.sleep_subscription = None
        self.wifi_probe_state.invalidate()
        self.wifi_connect_state.invalidate()
        if self.wifi_editor:
            self.wifi_editor.entry.set_text("")
        self.ethernet_probe_state.invalidate()
        self.bluetooth_probe_state.invalidate()
        self.audio_probe_state.invalidate()
        self.playback_audio_probe_state.invalidate()
        self.time_sync_probe_state.invalidate()
        self.pointer_probe_state.invalidate()
        if hasattr(self, "sca_login_cancelled"):
            self.sca_login_cancelled.set()
        return False

    # ---- 通用 UI 助手 ----
    def page_scroller(self):
        sc = Gtk.ScrolledWindow()
        sc.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sc.set_vexpand(True)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=SPACE["section"])
        box.set_hexpand(True)
        box.set_margin_top(SPACE["block"]); box.set_margin_bottom(SPACE["page"])
        box.set_margin_start(SPACE["section"]); box.set_margin_end(SPACE["section"])
        sc.set_child(box)
        return sc, box

    def toast(self, text, severity=None):
        """Show actionable feedback with opaque, WCAG-AA contrast."""
        detail = str(text or "操作未返回可读结果。")
        text = summarize_feedback_text(detail)
        log_path = write_feedback_detail_log(detail)
        if detail != text and log_path:
            text = "%s\n\n详情已写入：%s" % (text, log_path)
        if severity not in {"info", "warning", "error"}:
            severity = "error" if any(word in text for word in ("失败", "错误", "不可用", "未成功", "拒绝")) else "info"
        headings = {
            "info": "操作结果",
            "warning": "需要注意",
            "error": "操作失败",
        }
        dlg = Adw.MessageDialog(transient_for=self, heading=headings[severity], body=text)
        dlg.add_css_class("ming-feedback-dialog")
        dlg.add_css_class("feedback-%s" % severity)
        dlg.add_response("ok", "好的")
        dlg.present()
        if severity in {"warning", "error"} and getattr(self, "native_shell", False):
            try:
                module = native_sound_module()
                if module:
                    module.play_async("warning")
            except Exception:
                pass

    def backend_get(self, key, default=None):
        rc, output, _error = run([SETTINGS_BACKEND, "get", key], timeout=6)
        if rc != 0:
            return default
        try:
            result = json.loads(output)
        except (TypeError, ValueError):
            return default
        return result.get("value", default) if result.get("ok") else default

    def backend_get_async(self, key, default, callback):
        if self.native_shell and (key.startswith(("care.", "appearance.", "dock.")) or key in SOUND_SWITCH_KEYS):
            def read():
                section, name = key.split(".")
                data = read_preferences(native_config("settings.json"))
                value = data.get(section, {}).get(name, default)
                if type(default) is float and type(value) in (int, float):
                    return float(value)
                return value if type(value) is type(default) else default

            run_task_async(read, lambda value, error: callback(value if not error else None))
            return

        def done(rc, output, _error):
            value = None
            if rc == 0:
                try:
                    result = json.loads(output)
                    if isinstance(result, dict) and result.get("ok") is True:
                        value = result.get("value")
                except (TypeError, ValueError):
                    pass
            callback(value)

        run_capture_async([SETTINGS_BACKEND, "get", key], timeout=6, on_done=done)

    def backend_set_async(self, key, value, success_text=None, on_complete=None):
        command = [SETTINGS_BACKEND, "set", key, json.dumps(value, ensure_ascii=False)]

        def done(rc, output, error):
            try:
                result = json.loads(output) if output else {}
            except (TypeError, ValueError):
                result = {}
            if not isinstance(result, dict):
                result = {}
            success = rc == 0 and result.get("ok") is True and result.get("value") == value
            if success:
                if self.native_shell and key in ("care.enabled","care.contrast"):
                    self._sync_window_controls()
                if self.native_shell and key in ("care.enabled","care.cursor_scale","appearance.cursor_theme","appearance.cursor_size"):
                    self._sync_cursor()
                if key == "appearance.glass":
                    (self.add_css_class if value == "solid" else self.remove_css_class)("ming-solid")
                if success_text:
                    self.toast(success_text)
            else:
                self.toast(result.get("error") or error or "无法确认设置已保存。", "warning")
            if on_complete:
                on_complete(success, result)

        if self.native_shell and (key.startswith(("care.", "appearance.", "dock.")) or key in SOUND_SWITCH_KEYS):
            def saved(actual, error):
                done(1 if error else 0, json.dumps({"ok": not error, "value": actual}), error)
            run_task_async(lambda: save_preference(native_config("settings.json"), key, value), saved)
        else:
            run_capture_async(command, timeout=12, on_done=done)

    def schedule_backend_value(self, key, value, delay=220):
        previous = self.backend_timers.pop(key, None)
        if previous:
            GLib.source_remove(previous)

        def apply_value():
            self.backend_timers.pop(key, None)
            self.backend_set_async(key, value)
            return False

        self.backend_timers[key] = GLib.timeout_add(delay, apply_value)

    def backend_switch_row(self, title, subtitle, key, default=False, on_change=None):
        """布尔开关行。

        `on_change(active)` 在**用户**翻转开关时被调用（异步回读完成后才连
        `notify::active`，所以程序性 set_active 不会误触发）。用于联动置灰
        之类的跨控件依赖 —— 没有它就只能自己去轮询另一个控件。
        """
        row = Adw.SwitchRow(title=title, subtitle=subtitle)
        row.set_active(bool(default))
        row.set_sensitive(False)

        def loaded(value):
            if type(value) is not bool:
                row.set_subtitle("无法读取此设置，请检查设置服务。")
                return
            row.set_active(value)

            def changed(control, _prop):
                nonlocal value
                requested = control.get_active()
                if requested == value:
                    return
                control.set_sensitive(False)

                def completed(success, result):
                    nonlocal value
                    if success:
                        value = requested
                    else:
                        control.set_active(value)
                    control.set_sensitive(True)
                    if on_change:
                        on_change(value)

                self.backend_set_async(key, requested, on_complete=completed)

            row.connect("notify::active", changed)
            if on_change is not None:
                on_change(value)
            row.set_sensitive(True)

        self.backend_get_async(key, default, loaded)
        return row

    def backend_combo_row(self, title, subtitle, key, labels, values, default_index=0):
        model = Gtk.StringList.new(labels)
        row = Adw.ComboRow(title=title, subtitle=subtitle, model=model)
        row.set_selected(default_index)
        row.set_sensitive(False)
        row.backend_reconciling = False
        row.last_confirmed_value = values[default_index]

        def loaded(current):
            if current is None and key != "compositor_profile":
                row.set_subtitle("无法读取此设置，请检查设置服务。")
                return
            selected = values.index(current) if current in values else default_index
            row.set_selected(selected)
            row.last_confirmed_value = values[selected]

            def changed(control, _prop):
                if control.backend_reconciling:
                    return
                requested = values[min(control.get_selected(), len(values) - 1)]
                control.set_sensitive(False)

                def completed(success, result):
                    if success:
                        control.last_confirmed_value = result.get("value", requested)
                        control.set_sensitive(True)
                        return
                    if key != "compositor_profile":
                        control.backend_reconciling = True
                        control.set_selected(values.index(control.last_confirmed_value))
                        control.backend_reconciling = False
                        control.set_sensitive(True)
                        return

                    def restore_selection(actual):
                        actual = actual if actual in values else control.last_confirmed_value
                        control.backend_reconciling = True
                        control.set_selected(values.index(actual))
                        control.backend_reconciling = False
                        control.last_confirmed_value = actual
                        control.set_sensitive(True)

                    self.backend_get_async(
                        "compositor_profile", control.last_confirmed_value,
                        restore_selection)

                self.backend_set_async(key, requested, on_complete=completed)

            row.connect(
                "notify::selected", changed)
            row.set_sensitive(True)

        self.backend_get_async(key, values[default_index], loaded)
        return row

    def backend_scale_row(self, title, subtitle, key, lower, upper, step, default,
                          gate=None):
        """整数滑条行。

        `gate()` 返回 False 时本行置灰（联动用）。**它在 `loaded()` 内部被调**，
        不是在构造时调 —— 因为异步回读结束时这里会 `set_sensitive(True)`，
        任何在外层设置的置灰都会被覆盖掉（今晚在 `read_aloud` 上踩过同一个坑：
        结果就是"关掉总开关后滑条又能拖了"）。
        """
        row = Adw.ActionRow(title=title, subtitle=subtitle)
        adjustment = Gtk.Adjustment(
            value=float(default), lower=lower, upper=upper,
            step_increment=step, page_increment=max(step, (upper - lower) / 5))
        scale = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL, adjustment=adjustment)
        scale.set_digits(0)
        scale.set_draw_value(True)
        scale.set_size_request(240, -1)
        scale.set_valign(Gtk.Align.CENTER)
        scale.set_sensitive(False)

        def loaded(value):
            if type(value) not in (int, float):
                row.set_subtitle("无法读取此设置，请检查设置服务。")
                return
            adjustment.set_value(float(value))
            scale.connect(
                "value-changed",
                lambda control: self.schedule_backend_value(
                    key, int(round(control.get_value()))))
            # gate 的最后裁决必须在这里 —— 见 docstring。
            scale.set_sensitive(bool(gate()) if gate is not None else True)

        self.backend_get_async(key, default, loaded)
        row.add_suffix(scale)
        row.row_scale = scale
        return row

    def backend_float_scale_row(self, title, subtitle, key, lower, upper, step,
                                default, digits=2):
        """浮点档位滑条。

        `backend_scale_row` 只取整（`int(round(...))`），而契约 §5.10 的
        `care.icon_scale` / `care.text_scale` / `care.cursor_scale` 都是
        1.0–2.0 之间的小数 —— 用整数滑条会把 1.25 吃成 1，等于没生效。
        """
        row = Adw.ActionRow(title=title, subtitle=subtitle)
        adjustment = Gtk.Adjustment(
            value=float(default), lower=lower, upper=upper,
            step_increment=step, page_increment=max(step, (upper - lower) / 5))
        scale = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL, adjustment=adjustment)
        scale.set_digits(digits)
        scale.set_draw_value(True)
        scale.set_size_request(240, -1)
        scale.set_valign(Gtk.Align.CENTER)
        scale.set_sensitive(False)

        def loaded(value):
            if type(value) not in (int, float):
                row.set_subtitle("无法读取此设置，请检查设置服务。")
                return
            adjustment.set_value(float(value))
            scale.connect(
                "value-changed",
                lambda control: self.schedule_backend_value(
                    key, round(float(control.get_value()), digits)))
            scale.set_sensitive(True)

        self.backend_get_async(key, default, loaded)
        row.add_suffix(scale)
        return row

    def backend_collection_row(self, title, subtitle, list_args, set_args):
        row = Adw.ComboRow(
            title=title, subtitle=subtitle,
            model=Gtk.StringList.new(["正在读取..."]))
        row.set_sensitive(False)

        def loaded(rc, output, error):
            try:
                result = json.loads(output) if rc == 0 else {}
            except (TypeError, ValueError):
                result = {}
            if not isinstance(result, dict):
                result = {}
            items = result.get("items") if result.get("ok") is True else None
            if not isinstance(items, list) or not all(
                    isinstance(item, dict) and isinstance(item.get("id"), str) for item in items):
                items = []
            if not items:
                row.set_model(Gtk.StringList.new(["不可用"]))
                row.set_subtitle(error or result.get("error") or subtitle)
                return
            row.choice_ids = [item["id"] for item in items]
            row.set_model(Gtk.StringList.new([item.get("label", item["id"]) for item in items]))
            selected = next(
                (index for index, item in enumerate(items) if item.get("selected")), Gtk.INVALID_LIST_POSITION)
            row.set_selected(selected)

            def changed(control, _prop):
                nonlocal selected
                index = control.get_selected()
                if index == selected or index >= len(control.choice_ids):
                    return
                control.set_sensitive(False)

                def completed(success):
                    nonlocal selected
                    if success:
                        selected = index
                    else:
                        control.set_selected(selected)
                    control.set_sensitive(True)

                self.backend_command_async(set_args + [control.choice_ids[index]], on_complete=completed)

            row.connect("notify::selected", changed)
            row.set_sensitive(True)

        run_capture_async([SETTINGS_BACKEND] + list_args, timeout=8, on_done=loaded)
        return row

    def backend_command_async(self, args, success_text=None, on_complete=None):
        expected = (args[-1] == "true") if args[0] == "autostart" else args[-1]

        def done(rc, output, error):
            try:
                result = json.loads(output) if output else {}
            except (TypeError, ValueError):
                result = {}
            if not isinstance(result, dict):
                result = {}
            success = rc == 0 and result.get("ok") is True and result.get("value") == expected
            if success:
                if success_text:
                    self.toast(success_text)
            else:
                self.toast(result.get("error") or error or "设置未生效", "warning")
            if on_complete:
                on_complete(success)

        run_capture_async([SETTINGS_BACKEND] + list(args), timeout=10, on_done=done)

    def load_autostart_group(self, group):
        loading = Adw.ActionRow(title="正在读取登录启动项...")
        group.add(loading)

        def changed(control, _param, name):
            requested = control.get_active()
            if requested == control.last_confirmed_value:
                return
            control.set_sensitive(False)

            def completed(success):
                if success:
                    control.last_confirmed_value = requested
                else:
                    control.set_active(control.last_confirmed_value)
                control.set_sensitive(True)

            self.backend_command_async(["autostart", name, "true" if requested else "false"],
                                       on_complete=completed)

        def loaded(rc, output, error):
            group.remove(loading)
            try:
                result = json.loads(output) if rc == 0 else {}
            except (TypeError, ValueError):
                result = {}
            if not isinstance(result, dict):
                result = {}
            items = result.get("items") if result.get("ok") is True else None
            if not isinstance(items, list) or not all(
                    isinstance(item, dict) and isinstance(item.get("id"), str)
                    and isinstance(item.get("label"), str) for item in items):
                items = []
            if not items:
                group.add(Adw.ActionRow(
                    title="没有可管理的启动项",
                    subtitle=error or result.get("error") or "系统未返回启动项"))
                return
            for item in items:
                row = Adw.SwitchRow(
                    title=item["label"], subtitle=item["id"])
                row.set_use_markup(False)
                row.last_confirmed_value = bool(item.get("enabled"))
                row.set_active(row.last_confirmed_value)
                row.set_sensitive(not item.get("protected", False) and item["id"] != "ming-polkit.desktop")
                row.connect("notify::active", changed, item["id"])
                group.add(row)

        run_capture_async(
            [SETTINGS_BACKEND, "autostart", "list"], timeout=8, on_done=loaded)

    # ---- 1. 账户管理：重设密码 ----
    def build_home(self):
        sc, box = self.page_scroller()
        box.add_css_class("ming-detail-page")
        actions = Adw.PreferencesGroup(title="快速入口")
        box.append(actions)

        def shortcut(icon, title, subtitle, button):
            row = self.button_row(title, subtitle, button)
            image = settings_glyph(icon, 19)
            image.add_css_class("ming-shortcut-icon")
            row.add_prefix(image)
            actions.add(row)

        wifi = Gtk.Button(label="打开网络")
        wifi.connect("clicked", lambda _button: self.navigate_to_page("网络与蓝牙"))
        shortcut("network-wireless-symbolic", "连接 Wi-Fi", "扫描网络、输入密码并查看连接结果。", wifi)

        update = Gtk.Button(label="检查更新")
        update.connect("clicked", lambda _button: self.navigate_to_page("系统更新"))
        shortcut("software-update-available-symbolic", "系统更新", "查看已签名的系统更新，不会自动安装。", update)

        display = Gtk.Button(label="打开显示")
        display.connect("clicked", lambda _button: self.navigate_to_page("显示与无障碍"))
        shortcut("preferences-desktop-display-symbolic", "调节屏幕", "调整分辨率、方向和界面大小。", display)

        appearance = Gtk.Button(label="打开外观")
        appearance.connect("clicked", lambda _button: self.navigate_to_page("外观与指针"))
        shortcut("preferences-desktop-theme-symbolic", "换壁纸", "选择主题、字体大小和内置壁纸。", appearance)

        audio = Gtk.Button(label="打开声音")
        audio.connect("clicked", lambda _button: self.navigate_to_page("声音与亮度" if self.native_shell else "高级设置"))
        shortcut("volume-speaker-symbolic", "修复声音", "选择输出设备或运行声音播放修复。", audio)

        account = Gtk.Button(label="打开账户")
        account.connect("clicked", lambda _button: self.navigate_to_page("Ming 账户"))
        shortcut("avatar-default-symbolic", "重设密码", "管理本机登录密码和授权。离线也能使用这台电脑。", account)
        if self.native_shell:
            tools = Adw.PreferencesGroup(title="电脑维护")
            box.append(tools)
            self.add_tool(tools, "电脑管家 · 铭卫", "体检、清理缓存、检查驱动和扫描文件。", "ming-care")
            self.add_tool(tools, "任务管理器 · 铭察", "查看资源占用，处理无响应的应用。", "ming-monitor")
        return sc

    def build_account(self):
        sc, box = self.page_scroller()
        sca = Adw.PreferencesGroup(title="Ming 账户",
                                   description="由 Scallion 提供。登录后，支持的应用共享订阅和额度。"
                                               "跳过登录也能使用本机功能和系统更新。")
        self.build_sca_account(sca)
        box.append(sca)

        role = local_account_label()
        pw_grp = Adw.PreferencesGroup(title="%s · %s" % (role, USER),
                                      description="此密码用于登录和确认本机操作。连接或退出 Scallion 不会改变本机密码。")
        if self.native_shell:
            def refresh_protection():
                def explain(rc, output, _error):
                    message = {
                        "deferred": "这台电脑尚未启用密码保护。任何在场的人都能访问桌面。请在独立的本机设置界面完成首次设密。",
                        "password": "登录和解锁沿用本机密码。改密后请重新生成离线恢复码。云账户不会跟着更改。",
                        "empty": "还没有本机密码。目前只能遮屏，任何人都能唤醒。建议设置至少 8 个字符的本机密码。",
                        "locked": "此账户已停用密码登录。请使用登录与恢复中的受支持方式。",
                        "expired": "请联系本机管理员检查账户或密码的有效期。",
                    }
                    pw_grp.set_description(message.get(output.strip() if rc == 0 else "",
                        "无法确认当前保护状态。系统仍会验证本机身份。"))
                    stage = output.strip() if rc == 0 else ""
                    deferred = stage == "deferred"
                    if deferred and pw_grp.get_parent() == box:
                        # The local protection step must be visible without
                        # scrolling through the optional cloud account.
                        box.reorder_child_after(pw_grp, None)
                    self.first_pass_button.set_visible(deferred)
                    for control in (self.pw1, self.pw2, self.save_password_button):
                        control.set_visible(not deferred)
                    supported = False
                    if stage == "password" and USER == "ming" and Path("/usr/libexec/ming-owner-access").is_file():
                        try:
                            support = Path("/usr/lib/ming-os/lightdm27/recovery27.py")
                            spec = importlib.util.spec_from_file_location("local_recovery", support)
                            gate = importlib.util.module_from_spec(spec)
                            spec.loader.exec_module(gate)
                            supported = gate.supported(USER)
                        except (ValueError, OSError, ImportError, AttributeError):
                            pass
                    self.recovery_controls.set_visible(supported)
                run_capture_async(["/usr/libexec/ming-login-state"], timeout=4, on_done=explain)
            self.refresh_login_protection = refresh_protection
        self.pw1 = Adw.PasswordEntryRow(title="新密码")
        self.pw2 = Adw.PasswordEntryRow(title="确认新密码")
        if self.touch:
            for field in (self.pw1, self.pw2):
                field.add_suffix(self.touch.keyboard(field))
        pw_grp.add(self.pw1)
        pw_grp.add(self.pw2)
        btn = Gtk.Button(label="保存密码")
        btn.add_css_class("suggested-action")
        btn.set_margin_top(12)
        btn.connect("clicked", self.on_set_password)
        self.save_password_button = btn
        pw_grp.add(btn)
        if self.native_shell:
            self.first_pass_button = Gtk.Button(label="设置本机密码", visible=False)
            self.first_pass_button.add_css_class("suggested-action")
            self.first_pass_button.connect("clicked", self.request_owner_enrollment)
            pw_grp.add(self.first_pass_button)
            self.recovery_controls = Adw.ExpanderRow(title="离线恢复码",
                subtitle="提前保存，忘记密码时在本机使用一次。不会上传。", visible=False)
            for label, action in (("生成或更换恢复码", "new-code"), ("停用恢复码", "revoke")):
                control = Gtk.Button(label=label)
                control.connect("clicked", self.manage_local_code, action)
                self.recovery_controls.add_row(control)
            pw_grp.add(self.recovery_controls)
            refresh_protection()
        box.append(pw_grp)
        if self.native_shell:
            rescue = Adw.ExpanderRow(
                title="登录与恢复", subtitle="离线使用、忘记密码和已有的其他账户")
            if (Path("/etc/ming-update/scallion-recovery-pin.json").is_file()
                    and Path("/usr/libexec/ming-scallion-recovery-settings").is_file()):
                recovery_row = Adw.ActionRow(title="Scallion 账户恢复",
                    subtitle="提前验证本机密码并绑定，忘记密码时在另一台设备确认。")
                recovery_button = Gtk.Button(label="管理绑定", valign=Gtk.Align.CENTER)
                recovery_button.connect("clicked", lambda *_: subprocess.Popen(
                    ["/usr/libexec/ming-scallion-recovery-settings"]))
                recovery_row.add_suffix(recovery_button)
                rescue.add_row(recovery_row)
            rescue.add_row(Adw.ActionRow(
                title="本地身份与云账户相互独立",
                subtitle="没有网络时仍使用本机密码登录。在登录界面按 F2，可切换到其他已有的本地账户。"))
            rescue.add_row(Adw.ActionRow(
                title="忘记本机密码",
                subtitle="如有其他已授权的管理账户，可从该账户请求恢复。否则请使用可信恢复介质，先备份资料。加密资料仍需要原有凭据或恢复密钥。"))
            leave = Gtk.Button(label="注销…", valign=Gtk.Align.CENTER)

            def show_logout(_button):
                # Ask the existing Shell to present its own confirmation only.
                # Session1 retains the trusted peer check and decides the action.
                runtime = os.environ.get("XDG_RUNTIME_DIR")
                try:
                    if not runtime or not Path(runtime).is_absolute():
                        raise OSError()
                    directory = Path(runtime) / "ming"
                    if (directory.resolve(strict=True) != directory or
                            any(path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o022
                                for path in (Path(runtime), directory))):
                        raise OSError()
                    with tempfile.NamedTemporaryFile(mode="w", dir=directory, delete=False) as request:
                        request.write("session-logout\n")
                    try:
                        os.replace(request.name, directory / "shell-request")
                    finally:
                        if os.path.exists(request.name):
                            os.unlink(request.name)
                    self.toast("请在桌面确认注销。取消后可继续使用当前应用。")
                except OSError:
                    self.toast("无法打开注销确认。可在桌面按 Super + Shift + Q 重试。", "warning")

            leave.connect("clicked", show_logout)
            advanced = Adw.ActionRow(title="注销本机账户", subtitle="先保存文件。注销后可选择其他已有的本机账户。")
            advanced.add_suffix(leave)
            rescue.add_row(advanced)
            pw_grp.add(rescue)
            self.developer_panel = native_page_module("ming_developer27").build_panel(self)
            box.append(self.developer_panel)
        return sc

    def sca_client(self):
        account_module = Path("/usr/local/lib/ming-os/ming_sca_settings.py")
        if not account_module.is_file():
            account_module = Path(__file__).with_name("ming_sca_settings.py")
        spec = importlib.util.spec_from_file_location("ming_sca_settings", account_module)
        broker = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(broker)
        return broker

    def build_sca_account(self, group):
        broker = self.sca_client()
        status = Adw.ActionRow(title="登录状态", subtitle="正在检查登录状态…")
        status.set_use_markup(False)
        group.add(status)
        sign_in = Gtk.Button(label="浏览器登录")
        sign_in.add_css_class("suggested-action")
        sign_out = Gtk.Button(label="退出登录")
        refresh = Gtk.Button(label="刷新")
        actions = Gtk.Box(spacing=8, halign=Gtk.Align.START)
        actions.set_margin_top(8)
        actions.set_margin_bottom(8)
        for control in (sign_in, sign_out):
            control.set_valign(Gtk.Align.CENTER)
            actions.append(control)
        refresh.set_valign(Gtk.Align.CENTER)
        status.add_suffix(refresh)
        group.add(actions)
        usage = Adw.ActionRow(title="订阅与共享额度", visible=False)
        usage.set_use_markup(False)
        group.add(usage)
        services = Adw.ExpanderRow(title="应用与云服务", subtitle="正在读取本机偏好…")
        group.add(services)
        services.add_row(Adw.ActionRow(
            title="仅适用于当前本机用户",
            subtitle="这些偏好适用于使用系统账户服务的应用，不限制其他联网方式。"
                     "登录本身不会上传文件、历史记录或录音，也不会开启同步。"
                     "关闭服务会停止新请求，无法撤回已发送的内容。"))
        self.sca_login_cancelled = cancelled = threading.Event()
        busy = False
        logged_in = False
        can_sign_out = False
        last_session = None
        next_check = 0
        checking = False
        saving = False
        switches = {}
        saved = {}

        def sync_preferences(change=None):
            nonlocal saving
            if saving or cancelled.is_set():
                return
            if change is not None and saved.get(change[0]) is change[1]:
                return
            saving = True
            for row in switches.values():
                row.set_sensitive(False)

            def loaded(values, error):
                nonlocal saving, saved
                if cancelled.is_set():
                    return
                if error:
                    services.set_subtitle("偏好未确认，请刷新后重试。" if not saved else "更改未确认，请刷新后重试。")
                else:
                    saved = values
                    services.set_subtitle(f"{sum(saved.values())} 项已允许 · 本机用户偏好")
                for key, row in switches.items():
                    row.set_active(saved.get(key, False))
                    row.set_sensitive(key in saved and not error)
                saving = False

            run_task_async(lambda: broker.preferences(change), loaded)

        for key, (name, note) in broker.SERVICES.items():
            row = Adw.SwitchRow(title=name, subtitle=note, sensitive=False)
            switches[key] = row
            services.add_row(row)
            row.connect("notify::active", lambda switch, _prop, name=key:
                        sync_preferences((name, switch.get_active())))

        def controls(pending):
            nonlocal busy
            busy = pending
            sign_in.set_label("切换账户" if logged_in else "浏览器登录")
            sign_out.set_visible(can_sign_out)
            sign_in.set_sensitive(not busy)
            sign_out.set_sensitive(not busy)
            refresh.set_sensitive(not busy)

        def read_status(*_args, automatic=False, refresh_cloud=False):
            nonlocal checking
            if cancelled.is_set() or busy or checking:
                return
            checking = True
            if not automatic:
                controls(True)
                sync_preferences()

            def fetch():
                session = broker.session()
                if automatic and session == last_session and time.monotonic() < next_check:
                    return None
                details = broker.profile(refresh_cloud, session.get("revision")) if session["loggedIn"] else session
                return session, details

            def loaded(result, error):
                nonlocal logged_in, can_sign_out, checking, last_session, next_check
                checking = False
                if cancelled.is_set():
                    return
                if automatic and (busy or result is None and not error):
                    return
                if error:
                    last_session = None
                    logged_in = can_sign_out = False
                    usage.set_visible(False)
                    status.set_subtitle(error)
                else:
                    last_session, value = result
                    next_check = time.monotonic() + (20 if value["error"] else 60)
                    logged_in = value["loggedIn"]
                    can_sign_out = logged_in or value["error"] == "expired"
                    note = broker.ACCOUNT_ERRORS.get(value["error"])
                    if logged_in:
                        identity = value["username"] or "Ming 账户"
                        status.set_subtitle(identity + " · " + (note or "服务可用"))
                        usage.set_subtitle(value["subscription"] + "\n" + value["usage"])
                    else:
                        status.set_subtitle(note or "尚未登录")
                    usage.set_visible(logged_in)
                controls(False)

            run_task_async(fetch, loaded)

        def begin_login(_button):
            if busy:
                return
            controls(True)
            status.set_subtitle("正在请求授权链接…")

            def prepared(ticket, error):
                if cancelled.is_set():
                    return
                if error:
                    status.set_subtitle(error)
                    controls(False)
                    return
                try:
                    if not Gio.AppInfo.launch_default_for_uri(ticket["url"], None):
                        raise RuntimeError("browser launch declined")
                except (GLib.Error, RuntimeError):
                    status.set_subtitle("无法打开浏览器，请检查默认浏览器后重试。")
                    controls(False)
                    return
                status.set_subtitle(("授权成功后将替换当前账户。" if logged_in else "") +
                                    "请在浏览器确认授权。授权码为 " + ticket["code"])

                def completed(result, failure):
                    if cancelled.is_set():
                        return
                    controls(False)
                    if result == "approved":
                        read_status()
                    else:
                        status.set_subtitle(failure or broker.ACCOUNT_ERRORS.get(result, "登录未完成。"))

                run_task_async(lambda: broker.poll(ticket, cancelled), completed)

            run_task_async(broker.begin, prepared)

        def end_login(_button):
            revision = (last_session or {}).get("revision") if logged_in else None
            dialog = Adw.MessageDialog(transient_for=self, heading="退出 Ming 账户？",
                                       body="共用此账户的应用将停止发起新的账户请求。"
                                            "本地文档、系统更新和本机登录不受影响。")
            dialog.add_response("cancel", "取消")
            dialog.add_response("logout", "退出")
            dialog.set_default_response("cancel")
            dialog.set_close_response("cancel")
            dialog.set_response_appearance("logout", Adw.ResponseAppearance.DESTRUCTIVE)

            def confirmed(_dialog, response):
                if response != "logout" or busy or cancelled.is_set():
                    return
                controls(True)

                def completed(_value, error):
                    if cancelled.is_set():
                        return
                    controls(False)
                    if error:
                        status.set_subtitle(error)
                    else:
                        read_status()

                run_task_async(lambda: broker.logout(revision), completed)

            dialog.connect("response", confirmed)
            dialog.present()

        sign_in.connect("clicked", begin_login)
        sign_out.connect("clicked", end_login)
        refresh.connect("clicked", lambda _button: read_status(refresh_cloud=True))

        def monitor(*_args):
            if cancelled.is_set():
                return False
            if self.is_active() and group.get_mapped():
                read_status(automatic=True)
            return True

        self.connect("notify::is-active", monitor)
        GLib.timeout_add_seconds(5, monitor)
        read_status()

    def request_owner_enrollment(self, _button):
        dialog = Adw.MessageDialog(transient_for=self, heading="重启并设置本机密码？",
            body="请先保存正在编辑的内容。重启后在独立的本机界面输入两次新密码，无需联网。")
        dialog.add_response("cancel", "取消")
        dialog.add_response("setup", "立即重启设置")
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        def respond(_dialog, choice):
            if choice != "setup":
                return
            try:
                folder = Path.home()/".config/ming-os"
                folder.mkdir(mode=0o700, parents=True, exist_ok=True)
                if folder.resolve(strict=True) != folder or folder.stat().st_uid != os.getuid():
                    raise ValueError()
                with tempfile.NamedTemporaryFile(dir=folder, delete=False) as request:
                    request.write(b"enroll\n")
                    request.flush()
                    os.fsync(request.fileno())
                os.replace(request.name, folder/"request-owner-setup")
            except (OSError, ValueError):
                self.toast("无法保存设置请求，请检查个人存储。", "warning")
                return
            def done(rc, *_):
                if rc:
                    self.toast("暂未重启。下次正常启动时仍可设置密码。", "warning")
            run_capture_async(["/usr/bin/systemctl","reboot"], timeout=30, on_done=done)
        dialog.connect("response", respond)
        dialog.present()

    def manage_local_code(self, button, action):
        if action not in ("new-code", "revoke"):
            return
        prompt = Adw.MessageDialog(transient_for=self,
            heading="生成离线恢复码？" if action=="new-code" else "停用离线恢复码？",
            body="旧码将失效。请验证本机身份。该操作不涉及 Scallion、磁盘解密密钥或钥匙串。")
        prompt.add_response("cancel", "取消")
        prompt.add_response("confirm", "继续")
        prompt.set_default_response("cancel")
        prompt.set_close_response("cancel")
        def done(rc, output, _error):
            button.set_sensitive(True)
            if rc != 0:
                self.toast("未能完成操作，请确认本机授权和账户状态。", "warning")
            elif action == "revoke":
                self.toast("离线恢复码已停用。")
            elif re.fullmatch("[0-9]{40}", output):
                message = Adw.MessageDialog(transient_for=self, heading="请保存离线恢复码",
                    body="只显示这一次。请先抄写到安全的地方，不要截图或发给他人。")
                rows = [" ".join(output[n:n+4] for n in range(i, i+20, 4)) for i in (0,20)]
                code = Gtk.Label(label="\n".join(rows), selectable=False)
                code.add_css_class("monospace")
                message.set_extra_child(code)
                message.add_response("ok","我已保存")
                message.connect("response", lambda *_: code.set_text(""))
                message.present()
            else:
                self.toast("未能确认生成结果，请重新生成。", "warning")
        def confirm(_dialog, choice):
            if choice == "confirm":
                button.set_sensitive(False)
                run_capture_async(["/usr/bin/pkexec","/usr/libexec/ming-owner-access",action],
                                  timeout=95, on_done=done)
        prompt.connect("response", confirm)
        prompt.present()

    def on_set_password(self, _btn):
        p1 = self.pw1.get_text()
        p2 = self.pw2.get_text()
        if p1 != p2:
            self.toast("两次密码不一致。")
            return
        if not p1 and self.native_shell:
            self.toast("请输入新密码。留空不会取消登录保护。", "warning")
            return
        if not p1:
            # 只保留 26 系列旧桌面的兼容入口。
            run_capture_async(
                account_password_command(USER, clear=True),
                timeout=30,
                on_done=self.on_password_saved)
            return
        valid, error = validate_account_password(p1)
        if not valid:
            self.toast(error)
            return

        if self.native_shell and (len(p1) < 8 or len(p1.encode("utf-8")) > 511
                                  or not p1.isprintable()):
            self.toast("请使用至少 8 个可输入的字符，最多 511 字节。", "warning")
            return
        self.pw1.set_text("")
        self.pw2.set_text("")
        run_capture_stdin_async(
            account_password_command(USER), p1, timeout=30, on_done=self.on_password_saved)

    def on_password_saved(self, rc, output, error):
        if getattr(self, "refresh_login_protection", None):
            self.refresh_login_protection()
        try:
            result = json.loads(output or "{}")
        except (TypeError, ValueError):
            result = {}
        if rc == 0 and result.get("ok"):
            self.pw1.set_text("")
            self.pw2.set_text("")
            self.toast("账户密码状态已更新并确认。")
        else:
            self.toast("设置失败：%s" % (result.get("error") or error or "授权被取消"))

    def build_security(self):
        sc, box = self.page_scroller()
        self.security_page = sc
        fp = Path(__file__).with_name("ming_fingerprint27.py")
        if self.native_shell and fp.is_file():
            try:
                spec = importlib.util.spec_from_file_location("ming_fingerprint27", fp)
                helper = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(helper)
                box.append(helper.group())
            except (OSError, ImportError, RuntimeError, ValueError):
                box.append(Adw.PreferencesGroup(title="指纹识别", description="暂时无法读取指纹服务，本机密码仍可使用。"))
        self.security_admin_ready = False
        self.loading_security_state = True
        summary = Adw.PreferencesGroup(
            title="安全状态", description="显示防火墙、远程终端和安全更新的实际状态。")
        self.security_summary_row = Adw.ActionRow(
            title="正在检查", subtitle="正在读取系统保护状态...")
        self.security_admin_button = Gtk.Button(label="本机授权")
        self.security_admin_button.set_valign(Gtk.Align.CENTER)
        self.security_admin_button.connect("clicked", self.on_security_admin_setup)
        self.security_summary_row.add_suffix(self.security_admin_button)
        self.security_verify_button = Gtk.Button(label="授权核实", valign=Gtk.Align.CENTER, visible=False)
        self.security_verify_button.connect("clicked", lambda _: self.refresh_security_status(verify=True))
        self.security_summary_row.add_suffix(self.security_verify_button)
        summary.add(self.security_summary_row)
        self.agent_runtime_row = Adw.ActionRow(
            title="后台 AI Agent 接口",
            subtitle="正在检查隔离会话运行时；不会控制当前桌面。",
        )
        self.agent_grant_button = Gtk.Button(label="允许本次会话控制桌面")
        self.agent_grant_button.set_valign(Gtk.Align.CENTER)
        self.agent_grant_button.connect("clicked", self.on_agent_foreground_grant)
        self.agent_revoke_button = Gtk.Button(label="撤销前台权限")
        self.agent_revoke_button.set_valign(Gtk.Align.CENTER)
        self.agent_revoke_button.connect("clicked", self.on_agent_foreground_revoke)
        self.agent_stop_button = Gtk.Button(label="紧急停止")
        self.agent_stop_button.set_valign(Gtk.Align.CENTER)
        self.agent_stop_button.connect("clicked", self.on_agent_foreground_stop)
        self.agent_runtime_row.add_suffix(self.agent_grant_button)
        self.agent_runtime_row.add_suffix(self.agent_revoke_button)
        self.agent_runtime_row.add_suffix(self.agent_stop_button)
        have_agent = (os.access("/usr/local/bin/ming-agent-bridge", os.X_OK)
                      and os.access("/usr/local/bin/ming-agent", os.X_OK))
        if have_agent:
            summary.add(self.agent_runtime_row)
        box.append(summary)
        if self.native_shell:
            permissions = Adw.PreferencesGroup(title="隐私与访问")
            self.add_tool(permissions, "应用权限", "查看或撤回屏幕录制、麦克风、文件、网络和系统门户授权。", "ming-permissions")
            box.append(permissions)
            self.add_privacy_settings(box)

        controls = Adw.PreferencesGroup(
            title="保护设置", description="更改后会再次读取确认；失败会恢复原设置。")
        self.firewall_switch = Adw.SwitchRow(title="防火墙", subtitle="阻止未经请求的外部连接")
        self.ssh_switch = Adw.SwitchRow(
            title="远程终端", subtitle="开启后仍只允许局域网通过防火墙访问")
        self.security_updates_switch = Adw.SwitchRow(
            title="自动安全更新", subtitle="自动安装 Debian 安全修复")
        self.home_profile_switch = Adw.SwitchRow(
            title="家庭网络模式", subtitle="允许局域网发现；关闭时使用公共网络规则")
        for name, control in (
                ("firewall", self.firewall_switch), ("ssh", self.ssh_switch),
                ("security-updates", self.security_updates_switch),
                ("profile", self.home_profile_switch)):
            control.set_sensitive(False)
            control.connect("notify::active", self.on_security_toggle, name)
            controls.add(control)
        box.append(controls)
        GLib.idle_add(self.refresh_security_status)
        if have_agent:
            GLib.idle_add(self.refresh_agent_runtime_status)
        return sc

    def add_privacy_settings(self, box):
        privacy = Adw.PreferencesGroup(
            title="搜索与剪贴板", description="搜索默认在本机进行。使用 AI 时，先预览再确认发送。")
        box.append(privacy)
        row = Adw.SwitchRow(title="在全局搜索中显示文件",
                            subtitle="包括本机文件名和最近文件。重新打开搜索后生效，不影响开始菜单。")
        privacy.add(row)
        path = native_config("search.json")
        try:
            value = read_preferences(path).get("files", True)
            if type(value) is not bool:
                raise ValueError
        except (ValueError, OSError, RecursionError):
            row.set_sensitive(False)
            row.set_subtitle("无法读取搜索偏好，已暂停文件搜索。请检查 ming/search.json。")
        else:
            row.set_active(value)

            def changed(control, _param):
                nonlocal value
                requested = control.get_active()
                if requested == value:
                    return
                try:
                    value = save_preference(path, "files", requested)
                except (ValueError, OSError, RecursionError):
                    control.set_active(value)
                    self.toast("无法保存搜索偏好。请检查配置目录权限和剩余空间后重试。", "warning")

            row.connect("notify::active", changed)
        self.add_tool(privacy, "全局搜索", "查找应用、设置和修复工具，或输入算式。", "ming-search")
        manage = Gtk.Button(label="管理历史")
        manage.connect("clicked", self.open_clipboard_panel)
        privacy.add(self.button_row(
            "剪贴板历史 · Super + V",
            "默认关闭。可在面板中开启、清空或停用。本次登录的历史只保存在内存中。"
            "敏感标记无法识别所有密码和验证码，复制前请先停用。", manage))

    def open_clipboard_panel(self, _button):
        try:
            request_clipboard_panel()
        except OSError:
            self.toast("无法联系桌面，请在 Ming 桌面按 Super + V 管理剪贴板历史。", "warning")

    def refresh_agent_runtime_status(self):
        row = getattr(self, "agent_runtime_row", None)
        if row is None:
            return False

        def done(rc, output, error):
            if self.security_page.get_root() is not self:
                return False
            try:
                result = json.loads(output or "{}") if rc == 0 else {}
            except ValueError:
                result = {}
            if result.get("ok") and result.get("protocol") == "ming.agent.v1":
                row.set_title("后台 AI Agent 接口已就绪")
                row.set_subtitle("支持隔离图形会话；前台权限默认关闭，可按本次登录会话授予。")
            else:
                row.set_title("后台 AI Agent 接口未就绪")
                row.set_subtitle(error or result.get("message") or "运行时依赖尚未安装。")
            return False

        run_capture_async(
            ["/usr/local/bin/ming-agent-bridge", "capabilities"],
            timeout=8, on_done=done)
        return False

    def _run_agent_foreground_action(self, args, success_text):
        def done(rc, output, error):
            try:
                result = json.loads(output or "{}") if rc == 0 else {}
            except ValueError:
                result = {}
            if rc == 0 and result.get("ok"):
                self.toast(success_text, "info")
                self.refresh_agent_runtime_status()
            else:
                self.toast(result.get("message") or error or "Agent 前台操作未完成。", "warning")
            return False

        run_capture_async(args, timeout=8, on_done=done)

    def on_agent_foreground_grant(self, _button):
        self._run_agent_foreground_action(
            ["/usr/local/bin/ming-agent", "foreground", "grant",
             "--scope", "screen.read,screen.input,window.control,files.user,system.settings",
             "--confirm"],
            "已允许 Agent 在本次登录会话控制桌面。")

    def on_agent_foreground_revoke(self, _button):
        self._run_agent_foreground_action(
            ["/usr/local/bin/ming-agent", "foreground", "revoke"],
            "Agent 前台权限已撤销。")

    def on_agent_foreground_stop(self, _button):
        self._run_agent_foreground_action(
            ["/usr/local/bin/ming-agent", "foreground", "stop"],
            "Agent 前台控制已紧急停止。")

    def refresh_security_status(self, verify=False, confirmed=None):
        self.security_verify_button.set_sensitive(False)
        for control in (self.firewall_switch, self.ssh_switch,
                        self.security_updates_switch, self.home_profile_switch):
            control.set_sensitive(False)

        def admin_done(rc, output, _error):
            try:
                admin = json.loads(output or "{}") if rc == 0 else {}
            except ValueError:
                admin = {}
            self.security_admin_ready = (isinstance(admin, dict) and admin.get("ok") is True
                                         and admin.get("ready") is True)
            self.security_admin_button.set_visible(not self.security_admin_ready)
            load_security_status()
            return False

        def done(rc, output, error):
            if self.security_page.get_root() is not self:
                return False
            self.security_verify_button.set_sensitive(True)
            try:
                status = json.loads(output) if rc == 0 else {}
            except ValueError:
                status = {}
            if (not isinstance(status, dict) or status.get("ok") is not True or
                    not all(isinstance(status.get(key), dict)
                            for key in ("firewall", "ssh", "security_updates", "profile"))):
                self.security_summary_row.set_title("安全状态暂不可用")
                self.security_summary_row.set_subtitle(error or "无法读取系统保护状态。")
                self.security_verify_button.set_visible(self.native_shell and self.security_admin_ready)
                return False
            firewall = status.get("firewall") or {}
            profile = status.get("profile") or {}
            updates = status.get("security_updates") or {}
            ssh = status.get("ssh") or {}
            self.loading_security_state = True
            if self.native_shell:
                # An unprivileged status probe may be unable to inspect the ruleset.
                # Never substitute an installer default for effective protection.
                have_nft = os.access("/usr/sbin/nft", os.X_OK)
                have_updates = os.access("/usr/bin/unattended-upgrade", os.X_OK)
                unreadable = firewall.get("input_probe") == "unavailable"
                unverified = have_nft and (unreadable or (not firewall.get("rules_loaded")
                                                        and not verify and not confirmed))
                self.security_verify_button.set_visible(self.security_admin_ready and bool(unverified))
                self.firewall_switch.set_active(have_nft and bool(firewall.get("effective")))
                self.firewall_switch.set_subtitle(
                    "未安装 nftables。" if not have_nft else
                    ("已核实 Ming 入站规则，默认拒绝未匹配的外部连接。"
                     if firewall.get("persistent") else
                     "当前 Ming 入站规则已生效；开机恢复服务尚未确认。")
                    if firewall.get("effective") else
                    "未能读取 Ming 入站策略，请稍后重新核实。" if unreadable and (verify or confirmed) else
                    "尚未确认防火墙规则，请先授权核实。" if unverified else
                    "已加载 Ming 规则，但未确认入站保护生效。" if firewall.get("rules_loaded") else
                    "尚未加载 Ming 防火墙规则。")
                self.home_profile_switch.set_active(profile.get("effective") == "home")
                self.ssh_switch.set_active(bool(ssh.get("active")))
                self.ssh_switch.set_subtitle(
                    "管理 SSH 服务。网络可达性还取决于防火墙规则。" if ssh.get("installed")
                    else "未安装 SSH 服务器。")
                self.security_updates_switch.set_active(have_updates and bool(updates.get("effective")))
                self.security_updates_switch.set_subtitle(
                    "自动安装 Debian 安全修复" if have_updates else "未安装自动升级组件，仍可在更新中心手动检查。")
                can_change = self.security_admin_ready and have_nft and not unverified
                self.firewall_switch.set_sensitive(can_change)
                self.home_profile_switch.set_sensitive(can_change)
                self.ssh_switch.set_sensitive(can_change and bool(ssh.get("installed")))
                self.security_updates_switch.set_sensitive(self.security_admin_ready and have_updates)
            else:
                self.firewall_switch.set_active(bool(firewall.get("configured")))
                self.ssh_switch.set_active(bool(ssh.get("active") and ssh.get("firewall_allowed")))
                self.security_updates_switch.set_active(bool(updates.get("configured")))
                self.home_profile_switch.set_active(profile.get("configured") == "home")
                for control in (self.firewall_switch, self.ssh_switch,
                                self.security_updates_switch, self.home_profile_switch):
                    control.set_sensitive(self.security_admin_ready)
            self.loading_security_state = False
            if self.security_admin_ready:
                self.security_summary_row.set_title("安全状态已更新")
                self.security_summary_row.set_subtitle(
                    "防火墙%s · 远程终端%s · 安全更新%s" % (
                        "已开启" if self.firewall_switch.get_active() and firewall.get("effective") else "未确认生效",
                        "已开启" if ssh.get("active") else "已关闭",
                        "已开启" if self.security_updates_switch.get_active() and updates.get("effective") else "未生效"))
            else:
                self.security_summary_row.set_title("需要本机授权")
                self.security_summary_row.set_subtitle(
                    "请先在账户页面设置本机密码，再更改保护设置。")
            return False

        def load_security_status():
            if confirmed:
                done(0, confirmed, "")
                return
            command = ["/usr/local/sbin/ming-security-control", "status", "--json"]
            if verify and self.security_admin_ready:
                command.insert(0, "pkexec")
            run_capture_async(command, timeout=45 if verify else 10, on_done=done)

        run_capture_async(
            ["/usr/local/sbin/ming-admin-bootstrap", "status", "--user", USER, "--json"],
            timeout=10, on_done=admin_done)

    def on_security_admin_setup(self, _button):
        if not os.access("/usr/local/bin/ming-oobe-account", os.X_OK):
            self.navigate_to_page("Ming 账户")
            return
        def done(_rc, _output, _error):
            self.refresh_security_status()
        run_capture_async(
            ["/usr/local/bin/ming-oobe-account"], timeout=300, on_done=done)

    def on_security_toggle(self, control, _prop, name):
        if self.loading_security_state:
            return
        if not self.security_admin_ready:
            self.toast("请先在账户页面设置本机密码。")
            self.refresh_security_status()
            return
        value = ("home" if control.get_active() else "public") if name == "profile" else (
            "on" if control.get_active() else "off")
        for item in (self.firewall_switch, self.ssh_switch,
                     self.security_updates_switch, self.home_profile_switch):
            item.set_sensitive(False)

        def done(rc, output, error):
            try:
                result = json.loads(output or "{}")
            except ValueError:
                result = {}
            if not isinstance(result, dict):
                result = {}
            if rc != 0 or result.get("ok") is not True:
                self.toast("安全设置未能应用：%s" % (
                    result.get("error") or error or "授权被取消"))
            elif self.native_shell and name != "security-updates":
                # The privileged helper has already read the live rules. A new
                # unprivileged nft probe cannot replace that observation.
                self.refresh_security_status(confirmed=output)
                return False
            self.refresh_security_status()
            return False

        run_capture_async(
            ["pkexec", "/usr/local/sbin/ming-security-control", name, value],
            timeout=40, on_done=done)

    # ---- 2. 网络与蓝牙 ----
    def build_network(self):
        sc, box = self.page_scroller()
        self.network_page = sc
        pages = Gtk.Stack(vhomogeneous=False, hhomogeneous=False)
        tabs = Gtk.StackSwitcher(stack=pages, halign=Gtk.Align.START)
        tabs.add_css_class("ming-network-tabs")
        box.set_margin_top(6)
        box.append(tabs)
        box.append(pages)
        wifi_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        ethernet_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        bt_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        pages.add_titled(wifi_box, "wifi", "无线网络")
        pages.add_titled(ethernet_box, "ethernet", "有线网络")
        pages.add_titled(bt_box, "bluetooth", "蓝牙")

        time_grp = Adw.PreferencesGroup(
            title="时间同步", description="联网后会自动校时；不会改动您选择的时区。")
        self.time_sync_row = Adw.ActionRow(
            title="正在读取校时状态", subtitle="正在确认网络与系统校时服务...")
        self.time_sync_retry_btn = Gtk.Button(label="立即重试")
        self.time_sync_retry_btn.set_valign(Gtk.Align.CENTER)
        self.time_sync_retry_btn.connect("clicked", self.on_time_sync_retry)
        self.time_sync_row.add_suffix(self.time_sync_retry_btn)
        time_grp.add(self.time_sync_row)
        if self.native_shell:
            settings = Gtk.Button(label="日期与时间", valign=Gtk.Align.CENTER)
            settings.connect("clicked",lambda _button: self.navigate_to_page("日期与时间"))
            time_grp.add(self.button_row("时区与自动校时", "查看时间源和最近一次确认。", settings))
        box.append(time_grp)
        if self.native_shell:
            share = Adw.PreferencesGroup(title="局域网")
            self.add_tool(share, "手机互传 · 铭传", "同一局域网扫码配对，经电脑确认后收发文件。", "ming-share")
            box.append(share)

        ethernet_grp = Adw.PreferencesGroup(
            title="有线网络", description="只检测和修复指定有线接口，不重启整个 NetworkManager。")
        self.ethernet_status_row = Adw.ActionRow(
            title="正在检测有线网络", subtitle="正在读取网线、DHCP、路由、DNS 与互联网状态...")
        refresh_ethernet = Gtk.Button(label="刷新状态")
        refresh_ethernet.set_valign(Gtk.Align.CENTER)
        refresh_ethernet.connect("clicked", lambda _button: self.refresh_ethernet_status())
        self.ethernet_status_row.set_use_markup(False)
        self.ethernet_status_row.add_suffix(refresh_ethernet)
        verify_ethernet = Gtk.Button(label="验证互联网")
        verify_ethernet.set_valign(Gtk.Align.CENTER)
        verify_ethernet.set_tooltip_text("主动访问公开联网检测端点，以验证有线接口能否联网。")
        verify_ethernet.connect("clicked", lambda _button: self.refresh_ethernet_status(probe_internet=True))
        self.ethernet_status_row.add_suffix(verify_ethernet)
        ethernet_grp.add(self.ethernet_status_row)
        self.ethernet_detail_grp = ethernet_grp
        self.ethernet_rows = []
        self.ethernet_hotplug_view = ethernet_box
        ethernet_box.append(ethernet_grp)

        # WLAN 开关
        self.wifi_diagnostic = {
            "state": "checking", "present": False, "available": False,
            "title": "正在检测无线网络", "detail": "正在读取硬件与驱动状态..."}
        wifi_grp = Adw.PreferencesGroup()
        self.wifi_switch = Adw.SwitchRow(title="无线网络", subtitle="正在读取无线开关状态…")
        self.wifi_switch.add_css_class("ming-wifi-header")
        wifi_grp.add_css_class("ming-wifi-group")
        self.wifi_switch.add_prefix(settings_glyph("network-wireless-symbolic", 30, "#ffffff"))
        self.wifi_switch.set_sensitive(False)
        self.loading_wifi_state = True
        self.wifi_switch.connect("notify::active", self.on_wifi_toggle)
        wifi_grp.add(self.wifi_switch)
        wifi_box.append(wifi_grp)

        self.wifi_list_grp = Adw.PreferencesGroup(title="可用网络")
        self.wifi_list_grp.add_css_class("ming-wifi-group")
        self.wifi_scan_btn = Gtk.Button(label="重新扫描")
        self.wifi_scan_btn.add_css_class("flat")
        self.wifi_scan_btn.set_sensitive(False)
        self.wifi_scan_btn.connect("clicked", self.on_wifi_scan)
        self.wifi_list_grp.set_header_suffix(self.wifi_scan_btn)
        self.wifi_rows = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.wifi_rows.add_css_class("boxed-list")
        self.wifi_list_state_row = Adw.ActionRow(title="正在检测无线网络")
        self.wifi_list_state_row.set_use_markup(False)
        self.wifi_rows.append(self.wifi_list_state_row)
        self.wifi_list_grp.add(self.wifi_rows)
        wifi_box.append(self.wifi_list_grp)

        manage = Gtk.Button(label="管理已保存的网络", halign=Gtk.Align.END)
        manage.add_css_class("flat")
        manage.connect("clicked", lambda _button: self.open_network_manager())
        wifi_box.append(manage)
        diagnostics = Adw.PreferencesGroup(
            title="无线诊断", description="检查硬件、驱动与固件状态。b43 私有固件不可内置。")
        self.wifi_diagnostic_row = Adw.ActionRow(
            title=self.wifi_diagnostic["title"],
            subtitle=self.wifi_diagnostic["detail"])
        self.wifi_diagnostic_row.set_use_markup(False)
        refresh_wifi = Gtk.Button(label="刷新状态", valign=Gtk.Align.CENTER)
        refresh_wifi.connect("clicked", self.on_wifi_status_refresh)
        self.wifi_diagnostic_row.add_suffix(refresh_wifi)
        diagnostics.add(self.wifi_diagnostic_row)
        self.wifi_repair_btn = Gtk.Button(label="修复无线网络")
        self.wifi_repair_btn.set_margin_top(6)
        self.wifi_repair_btn.connect("clicked", self.on_wifi_repair)
        diagnostics.add(self.wifi_repair_btn)
        self.wifi_usb_help_btn = Gtk.Button(label="USB 网卡兼容说明")
        self.wifi_usb_help_btn.set_visible(False)
        self.wifi_usb_help_btn.connect("clicked", lambda _button: self.show_usb_wifi_help())
        diagnostics.add(self.wifi_usb_help_btn)
        wifi_box.append(diagnostics)

        # 蓝牙状态与修复：全部来自 DeviceController 的结构化状态。
        bt_grp = Adw.PreferencesGroup(
            title="蓝牙", description="显示硬件、驱动、服务、rfkill 与控制器状态。")
        self.bt_status_row = Adw.ActionRow(
            title="正在检测蓝牙", subtitle="正在读取硬件与服务状态...")
        refresh_bluetooth = Gtk.Button(label="刷新状态")
        refresh_bluetooth.set_valign(Gtk.Align.CENTER)
        refresh_bluetooth.connect("clicked", lambda _button: self.refresh_bluetooth_status())
        self.bt_status_row.set_use_markup(False)
        self.bt_status_row.add_suffix(refresh_bluetooth)
        bt_grp.add(self.bt_status_row)
        self.bt_detail_row = Adw.ActionRow(
            title="蓝牙详细状态", subtitle="正在读取硬件型号、模块与控制器...")
        self.bt_detail_row.set_use_markup(False)
        bt_grp.add(self.bt_detail_row)
        self.bt_switch = Adw.SwitchRow(title="启用蓝牙")
        self.bt_switch.set_active(False)
        self.bt_switch.set_sensitive(False)
        self.loading_bt_state = True
        self.bt_switch.connect("notify::active", self.on_bt_toggle)
        bt_grp.add(self.bt_switch)
        self.bt_repair_button = Gtk.Button(label="修复蓝牙")
        self.bt_repair_button.add_css_class("suggested-action")
        self.bt_repair_button.connect("clicked", self.on_bluetooth_repair)
        self.bt_repair_row = self.button_row(
            "修复蓝牙", "仅在蓝牙服务停止或被 rfkill 阻止时可用。", self.bt_repair_button)
        self.bt_repair_row.set_visible(False)
        bt_grp.add(self.bt_repair_row)
        open_blueman = Gtk.Button(label="打开蓝牙设备管理器")
        open_blueman.set_margin_top(8)
        open_blueman.connect("clicked", lambda _b: self.launch_first_available(
            [["blueman-manager"]], "无法打开蓝牙管理器，请检查是否已安装 Blueman。"))
        bt_grp.add(open_blueman)
        bt_box.append(bt_grp)
        self.bt_peers = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.bt_peers.add_css_class("boxed-list")
        bt_box.append(self.bt_peers)
        self.watch_radio_sleep()
        self.wifi_hotplug_view = wifi_box
        self.bluetooth_hotplug_view = bt_box
        self.wifi_hotplug_fingerprint = wifi_hardware_fingerprint()
        self.bluetooth_hotplug_fingerprint = bluetooth_hardware_fingerprint()
        self.wifi_hotplug_timer = GLib.timeout_add_seconds(3, self.poll_radio_hotplug)
        GLib.idle_add(self.on_wifi_status_refresh, None)
        GLib.idle_add(self.refresh_ethernet_status)
        GLib.idle_add(self.refresh_bluetooth_status)
        GLib.idle_add(self.refresh_time_sync_status)

        return sc

    def watch_radio_sleep(self):
        def ready(_source, result, *_args):
            try:
                bus = Gio.bus_get_finish(result)
                if not self.radio_session.active:
                    return
                subscription = bus.signal_subscribe(
                    "org.freedesktop.login1", "org.freedesktop.login1.Manager",
                    "PrepareForSleep", "/org/freedesktop/login1", None,
                    Gio.DBusSignalFlags.NONE, self.on_radio_sleep)
                self.sleep_subscription = (bus, subscription)
                # Subscribe without activating either service. Only topology,
                # power and peer connection changes request a fresh diagnostic.
                for sender, interface, signal, arg0 in (
                    ("org.freedesktop.NetworkManager", "org.freedesktop.NetworkManager.Device", "StateChanged", None),
                    ("org.freedesktop.NetworkManager", "org.freedesktop.DBus.Properties",
                     "PropertiesChanged", "org.freedesktop.NetworkManager"),
                    ("org.freedesktop.NetworkManager", "org.freedesktop.DBus.Properties",
                     "PropertiesChanged", "org.freedesktop.NetworkManager.Device"),
                    ("org.freedesktop.NetworkManager", "org.freedesktop.DBus.Properties",
                     "PropertiesChanged", "org.freedesktop.NetworkManager.Device.Wired"),
                    ("org.freedesktop.NetworkManager", "org.freedesktop.DBus.Properties",
                     "PropertiesChanged", "org.freedesktop.NetworkManager.IP4Config"),
                    ("org.freedesktop.NetworkManager", "org.freedesktop.DBus.Properties",
                     "PropertiesChanged", "org.freedesktop.NetworkManager.IP6Config"),
                    ("org.bluez", "org.freedesktop.DBus.Properties",
                     "PropertiesChanged", "org.bluez.Adapter1"),
                    ("org.bluez", "org.freedesktop.DBus.Properties",
                     "PropertiesChanged", "org.bluez.Device1"),
                    ("org.bluez", "org.freedesktop.DBus.ObjectManager", "InterfacesAdded", None),
                    ("org.bluez", "org.freedesktop.DBus.ObjectManager", "InterfacesRemoved", None),
                    ("org.freedesktop.DBus", "org.freedesktop.DBus", "NameOwnerChanged", "org.bluez"),
                    ("org.freedesktop.DBus", "org.freedesktop.DBus",
                     "NameOwnerChanged", "org.freedesktop.NetworkManager"),
                ):
                    subscription = bus.signal_subscribe(
                        sender, interface, signal, None, arg0,
                        Gio.DBusSignalFlags.NONE, self.on_radio_bus_change)
                    self.radio_subscriptions.append(subscription)
            except GLib.Error:
                # Manual refresh still works in sessions without a system bus.
                return
        Gio.bus_get(Gio.BusType.SYSTEM, None, ready)

    def on_radio_bus_change(self, _bus, _sender, path, _interface, signal, parameters, *_args):
        if not self.radio_session.active or self.network_page.get_root() is not self:
            return
        if signal == "NameOwnerChanged":
            name, _old_owner, _new_owner = parameters.unpack()
            radio = {"org.bluez": "bluetooth", "org.freedesktop.NetworkManager": "wifi"}.get(name)
            if radio:
                self.radio_dirty[radio] = True
                if radio == "wifi":
                    self.radio_dirty["ethernet"] = True
        elif path.startswith("/org/freedesktop/NetworkManager"):
            if signal == "StateChanged":
                self.radio_dirty["wifi"] = True
                self.radio_dirty["ethernet"] = True
            elif signal == "PropertiesChanged":
                _interface_name, changed, invalidated = parameters.unpack()
                properties = set(changed) | set(invalidated)
                if {"WirelessEnabled", "WirelessHardwareEnabled", "Devices"} & properties:
                    self.radio_dirty["wifi"] = True
                if {"Devices", "Carrier", "Ip4Config", "Ip6Config", "Addresses", "AddressData",
                    "Gateway", "Nameservers", "NameserverData"} & properties:
                    self.radio_dirty["ethernet"] = True
        elif signal == "PropertiesChanged":
            interface_name, changed, invalidated = parameters.unpack()
            relevant = {"Powered"} if interface_name == "org.bluez.Adapter1" else {"Connected", "Paired", "Blocked"}
            if relevant & (set(changed) | set(invalidated)):
                self.radio_dirty["bluetooth"] = True
        elif signal in {"InterfacesAdded", "InterfacesRemoved"}:
            _object_path, interfaces = parameters.unpack()
            # Avoid reprobing on every discovered device. An adapter change,
            # already-paired arrival or peer removal can change the saved list.
            if "org.bluez.Adapter1" in interfaces or (
                    signal == "InterfacesAdded" and interfaces.get("org.bluez.Device1", {}).get("Paired")) or (
                    signal == "InterfacesRemoved" and "org.bluez.Device1" in interfaces):
                self.radio_dirty["bluetooth"] = True

    def on_radio_sleep(self, _bus, _sender, _path, _interface, _signal, parameters, *_args):
        if not self.radio_session.active or self.network_page.get_root() is not self:
            return
        self.radio_sleeping = bool(parameters.unpack()[0])
        session = self.radio_session.begin()
        self.wifi_probe_state.begin()
        self.wifi_connect_state.begin()
        self.bluetooth_probe_state.begin()
        self.ethernet_probe_state.begin()
        self.ethernet_busy = False
        self.radio_dirty["ethernet"] = True
        self.ethernet_status_row.set_title("等待有线网络恢复…")
        self.ethernet_status_row.set_subtitle("正在等待网卡和网络服务就绪。")
        for row in self.ethernet_rows:
            self.ethernet_detail_grp.remove(row)
        self.ethernet_rows = []
        self.wifi_connect_busy = self.wifi_toggle_busy = self.bt_busy = False
        self.close_wifi_editor()
        if self.wifi_connect_dialog:
            self.wifi_connect_dialog.response("cancel")
        if self.saved_wifi_window:
            self.saved_wifi_window.close()
        self.clear_wifi_rows()
        while self.bt_peers.get_first_child():
            self.bt_peers.remove(self.bt_peers.get_first_child())
        self.bt_repair_row.set_visible(False)
        self.bt_repair_button.set_label("修复蓝牙")
        self.bt_repair_button.set_sensitive(True)
        self.wifi_repair_btn.set_label("修复无线网络")
        self.wifi_repair_btn.set_sensitive(True)
        for control in (self.wifi_switch, self.wifi_scan_btn, self.bt_switch):
            control.set_sensitive(False)
        self.wifi_switch.set_subtitle("等待无线网络恢复…")
        self.wifi_diagnostic_row.set_title("等待无线网络恢复…")
        self.wifi_diagnostic_row.set_subtitle("正在等待无线网卡和网络服务就绪。")
        self.bt_status_row.set_title("等待蓝牙恢复…")
        self.bt_status_row.set_subtitle("正在等待蓝牙服务和控制器就绪。")
        self.bt_detail_row.set_subtitle("等待刷新…")
        if self.radio_sleeping:
            return

        def refresh():
            if not self.radio_session.accept(session) or self.network_page.get_root() is not self:
                return False
            if not (self.wifi_editor or self.wifi_connect_busy or self.wifi_toggle_busy):
                self.on_wifi_status_refresh(None)
            if not self.bt_busy:
                self.refresh_bluetooth_status()
            self.radio_dirty["ethernet"] = True
            self.poll_ethernet_hotplug()
            return False

        # NetworkManager and BlueZ restore connections independently. Re-read
        # once more after enumeration, without enabling radios or changing policy.
        GLib.timeout_add_seconds(1, refresh)
        GLib.timeout_add_seconds(9, refresh)

    def apply_time_sync_status(self, status):
        state = (status or {}).get("state", "failed")
        for css_class in ("ming-time-sync-ok", "ming-time-sync-waiting", "ming-time-sync-error"):
            self.time_sync_row.remove_css_class(css_class)
        if state == "synced":
            self.time_sync_row.set_title("已自动校时")
            self.time_sync_row.set_subtitle("时间已通过网络同步。时区保持为您当前的选择。")
            self.time_sync_row.add_css_class("ming-time-sync-ok")
        elif state == "waiting_network":
            self.time_sync_row.set_title("等待网络校时")
            network = (status or {}).get("network")
            self.time_sync_row.set_subtitle(
                "网络连接后会自动重试。" if network != "online" else "网络已连接，正在等待校时服务响应。")
            self.time_sync_row.add_css_class("ming-time-sync-waiting")
        elif state in ("manual", "unsupported", "checking", "waiting_server"):
            labels = {"manual": "手动设置时间", "unsupported": "无可用时间服务",
                      "checking": "等待校时确认", "waiting_server": "正在查找时间服务器"}
            self.time_sync_row.set_title(labels[state])
            self.time_sync_row.set_subtitle("请在日期与时间中检查自动校时开关和时间源。")
            self.time_sync_retry_btn.set_sensitive(state not in ("manual", "unsupported"))
            self.time_sync_row.add_css_class("ming-time-sync-waiting")
        elif state == "service_inactive":
            self.time_sync_row.set_title("校时服务尚未启动")
            self.time_sync_row.set_subtitle("可点击立即重试，系统会重新启动网络校时服务。")
            self.time_sync_row.add_css_class("ming-time-sync-waiting")
        elif state == "dbus_unavailable":
            self.time_sync_row.set_title("系统通信服务暂不可用")
            self.time_sync_row.set_subtitle("系统通信服务恢复后会自动重试校时；也可以重新登录后再试。")
            self.time_sync_row.add_css_class("ming-time-sync-error")
        else:
            self.time_sync_row.set_title("校时服务异常")
            self.time_sync_row.set_subtitle(
                (status or {}).get("error") or "无法读取系统校时服务；可尝试重试。")
            self.time_sync_row.add_css_class("ming-time-sync-error")

    def refresh_time_sync_status(self):
        generation = self.time_sync_probe_state.begin()
        self.time_sync_retry_btn.set_sensitive(False)

        def done(status, error):
            if not self.time_sync_probe_state.accept(generation):
                return False
            if self.network_page.get_root() is not self:
                return False
            self.time_sync_retry_btn.set_sensitive(True)
            snapshot = status or {"state": "failed", "error": error or "无法读取校时状态。"}
            self.apply_time_sync_status(snapshot)
            return False

        run_task_async(time_sync_snapshot, done)

    def on_time_sync_retry(self, _button):
        self.time_sync_retry_btn.set_sensitive(False)
        self.time_sync_row.set_title("正在请求网络校时")
        self.time_sync_row.set_subtitle("此操作在后台进行，不会阻塞设置或改变时区。")

        def done(rc, _output, error):
            if self.network_page.get_root() is not self:
                return False
            if rc != 0:
                self.time_sync_retry_btn.set_sensitive(True)
                self.apply_time_sync_status({
                    "state": "failed", "error": error or "校时服务未能启动。"})
                return False
            self.refresh_time_sync_status()
            return False

        run_capture_async(["pkexec", TIME_SYNC_HELPER, "sync"], timeout=80, on_done=done)

    def poll_ethernet_hotplug(self):
        if (self.network_page.get_root() is self and self.ethernet_hotplug_view.get_mapped()
                and self.radio_dirty["ethernet"] and not self.ethernet_busy):
            self.refresh_ethernet_status()

    def refresh_ethernet_status(self, probe_internet=False):
        if self.ethernet_busy or self.radio_sleeping:
            return False
        self.radio_dirty["ethernet"] = False
        self.ethernet_busy = True
        generation = self.ethernet_probe_state.begin()
        self.ethernet_status_row.set_title("正在检测有线网络")
        self.ethernet_status_row.set_subtitle(
            "正在验证互联网连接..." if probe_internet else "正在读取网线、DHCP、IP 地址与 DNS...")

        def done(snapshot, error):
            if not self.ethernet_probe_state.accept(generation):
                return False
            self.ethernet_busy = False
            if self.network_page.get_root() is not self:
                return False
            snapshot = snapshot if isinstance(snapshot, dict) else {"ok": False, "devices": [], "reason_text": error or "无法读取有线网络。"}
            devices = snapshot.get("devices") or []
            for row in getattr(self, "ethernet_rows", []):
                self.ethernet_detail_grp.remove(row)
            self.ethernet_rows = []
            if not devices:
                self.ethernet_status_row.set_title("未检测到有线网络" if snapshot.get("ok") else "有线网络检测失败")
                self.ethernet_status_row.set_subtitle(
                    snapshot.get("reason_text") or ("当前没有 NetworkManager 管理的有线网卡。"
                                                   if snapshot.get("ok") else "有线网络诊断暂不可用。"))
                return False
            def rank(device):
                internet = device.get("internet") or {}
                route = (internet.get("network_manager") or {}).get("route_confirmed")
                return (internet.get("state") == "online", bool(route),
                        device.get("state") in {"connected", "connected (externally)"},
                        device.get("carrier") is True)

            best = max(devices, key=rank)
            internet = best.get("internet") or {}
            if internet.get("state") == "online":
                title = "有线网络已联网"
            elif (internet.get("reason_code") == "E_ETHERNET_ROUTE_CONFIRMED" and
                  any((best.get(stack) or {}).get("gateway") for stack in ("ipv4", "ipv6"))):
                title = "有线网络已配置路由"
            elif best.get("state") in {"connected", "connected (externally)"} and not probe_internet:
                title = "有线网络已连接，互联网待验证"
            else:
                title = "有线网络需要检查"
            self.ethernet_status_row.set_title(title)
            self.ethernet_status_row.set_subtitle(
                snapshot.get("internet_probe_error") or internet.get("reason_text") or "已检测到有线网卡。")
            for device in devices:
                internet = device.get("internet") or {}
                ipv4 = device.get("ipv4") or {}
                ipv6 = device.get("ipv6") or {}
                detail_missing = "读取失败" if device.get("detail_read_ok") is False else "未获取"
                label = {"connected": "已连接", "connected (externally)": "外部连接",
                         "disconnected": "已断开", "connecting": "连接中", "disconnecting": "正在断开",
                         "unmanaged": "未由系统管理", "unavailable": "不可用",
                         "failed": "连接失败"}.get(device.get("state"), "状态待确认")
                title = "%s · %s" % (device.get("ifname") or "有线接口", label)
                carrier = {True: "已连接", False: "未连接"}.get(device.get("carrier"), "未确认")
                speed = device.get("speed_mbps")
                subtitle = (
                    "网线：%s · 速率：%s\nIP：%s · DNS：%s\n%s" % (
                        carrier, ("%s Mbps" % speed) if speed else "未知",
                        ", ".join((ipv4.get("addresses") or []) + (ipv6.get("addresses") or [])) or detail_missing,
                        ", ".join((ipv4.get("dns") or []) + (ipv6.get("dns") or [])) or detail_missing,
                        internet.get("reason_text") or "互联网连接待验证"))
                row = Adw.ActionRow(title=title, subtitle=subtitle)
                row.set_use_markup(False)
                repair = Gtk.Button(label="重连此接口")
                repair.set_valign(Gtk.Align.CENTER)
                repair.connect("clicked", self.on_ethernet_repair, device.get("ifname") or "")
                row.add_suffix(repair)
                self.ethernet_detail_grp.add(row)
                self.ethernet_rows.append(row)
            return False

        run_task_async(lambda: ethernet_status_snapshot(probe_internet), done)

    def on_ethernet_repair(self, button, ifname):
        if self.ethernet_busy or self.radio_sleeping:
            return
        if not ifname:
            self.toast("有线修复未执行：接口名称为空。", "warning")
            return
        self.ethernet_busy = True
        generation = self.ethernet_probe_state.begin()
        button.set_sensitive(False)
        button.set_label("正在重连...")

        def done(rc, output, error):
            if not self.ethernet_probe_state.accept(generation):
                return False
            self.ethernet_busy = False
            if self.network_page.get_root() is not self:
                return False
            button.set_sensitive(True)
            button.set_label("重连此接口")
            try:
                result = json.loads(output) if output else {}
            except (TypeError, ValueError):
                result = {}
            if rc == 0 and result.get("ok"):
                self.toast("已请求重连有线接口 %s。" % ifname, "info")
            else:
                self.toast(
                    "有线重连失败：%s" % (
                        result.get("reason_text") or error or "NetworkManager 未返回可读原因。"),
                    "error")
            self.refresh_ethernet_status()
            return False

        run_capture_async(
            device_control_cli_command("ethernet-repair", "--ifname", ifname, "--json"),
            timeout=30, on_done=done)

    def on_wifi_toggle(self, sw, _p):
        if self.loading_wifi_state or self.wifi_toggle_busy:
            return
        self.wifi_toggle_busy = True
        generation = self.wifi_probe_state.begin()
        sw.set_sensitive(False)
        self.wifi_scan_btn.set_sensitive(False)
        requested_enabled = bool(sw.get_active())
        previous_enabled = not requested_enabled
        state = "on" if requested_enabled else "off"

        def update_switch(active):
            self.loading_wifi_state = True
            try:
                sw.set_active(bool(active))
            finally:
                self.loading_wifi_state = False

        def write_done(rc, _output, write_error):
            if not self.wifi_probe_state.accept(generation):
                return False

            def readback_done(read_rc, output, read_error):
                if not self.wifi_probe_state.accept(generation):
                    return False
                self.wifi_toggle_busy = False
                sw.set_sensitive(True)
                normalized = (output or "").strip().casefold()
                known_states = {"enabled": True, "disabled": False}
                if read_rc != 0 or normalized not in known_states:
                    update_switch(previous_enabled)
                    detail = read_error or output or "NetworkManager 未返回 enabled/disabled。"
                    self.toast("无法确认无线网络实际状态：%s" % detail, "error")
                    self.on_wifi_status_refresh(None)
                    return False

                actual_enabled = known_states[normalized]
                if actual_enabled != requested_enabled:
                    update_switch(actual_enabled)
                    self.toast(
                        "无线网络切换未生效：实际状态仍为%s。" % (
                            "开启" if actual_enabled else "关闭"),
                        "error")
                elif rc != 0:
                    update_switch(actual_enabled)
                    self.toast(
                        "无线网络命令返回失败，但已读回实际状态：%s" % (
                            write_error or "NetworkManager 未提供原因"),
                        "error")
                if not actual_enabled:
                    self.close_wifi_editor()
                self.on_wifi_status_refresh(None)
                return False

            run_capture_async(
                ["env", "LC_ALL=C", "nmcli", "radio", "wifi"], timeout=6,
                on_done=readback_done)
            return False

        run_capture_async(
            ["env", "LC_ALL=C", "nmcli", "radio", "wifi", state], timeout=8,
            on_done=write_done)

    def poll_radio_hotplug(self):
        if not self.radio_session.active:
            return False
        if not self.radio_sleeping:
            self.poll_wifi_hotplug()
            self.poll_bluetooth_hotplug()
            self.poll_ethernet_hotplug()
        return True

    def poll_bluetooth_hotplug(self):
        if (self.network_page.get_root() is not self or self.bt_busy or
                not self.bluetooth_hotplug_view.get_mapped()):
            return
        fingerprint = bluetooth_hardware_fingerprint()
        changed = fingerprint is not None and fingerprint != self.bluetooth_hotplug_fingerprint
        if changed or self.radio_dirty["bluetooth"]:
            if fingerprint is not None:
                self.bluetooth_hotplug_fingerprint = fingerprint
            self.radio_dirty["bluetooth"] = False
            self.refresh_bluetooth_status()

    def poll_wifi_hotplug(self):
        if not self.radio_session.active:
            return False
        if (self.network_page.get_root() is not self or
                not self.wifi_hotplug_view.get_mapped()):
            return True
        if self.wifi_editor or self.wifi_connect_busy or self.wifi_toggle_busy:
            # Do not interrupt a password editor, connection or radio toggle.
            # Leave the previous fingerprint so the change is retried later.
            return True
        fingerprint = wifi_hardware_fingerprint()
        changed = fingerprint is not None and fingerprint != self.wifi_hotplug_fingerprint
        if changed or self.radio_dirty["wifi"]:
            if fingerprint is not None:
                self.wifi_hotplug_fingerprint = fingerprint
            self.radio_dirty["wifi"] = False
            self.on_wifi_status_refresh(None)
        return True

    def on_wifi_status_refresh(self, _button):
        if self.wifi_toggle_busy:
            return False
        generation = self.wifi_probe_state.begin()
        self.wifi_diagnostic_row.set_title("正在检测无线网络")
        self.wifi_diagnostic_row.set_subtitle("正在读取硬件、驱动、rfkill 与固件状态...")
        self.wifi_switch.set_sensitive(False)
        self.wifi_scan_btn.set_sensitive(False)
        self.wifi_scan_btn.set_label("重新扫描")

        def done(snapshot, error):
            if not self.wifi_probe_state.accept(generation):
                return False
            if self.network_page.get_root() is not self:
                return False
            required = {"title", "detail", "present", "available"}
            if (not isinstance(snapshot, dict) or not required <= snapshot.keys()
                    or any(type(snapshot[k]) is not bool for k in ("present", "available"))
                    or any(not isinstance(snapshot[k], str) for k in ("title", "detail"))):
                snapshot = None
            self.wifi_diagnostic = snapshot or {
                "state": "diagnostic_unavailable", "present": False, "available": False,
                "title": "无线网络检测失败", "detail": error or "未知错误"}
            if self.wifi_diagnostic.get("firmware_policy") == "unredistributable_b43":
                if self.wifi_diagnostic.get("state") == "firmware_external_required":
                    self.wifi_diagnostic["action"] = "show_b43_help"
                self.wifi_scan_btn.set_label("查看兼容说明")
            elif self.wifi_diagnostic.get("action") == "show_usb_wifi_help":
                self.wifi_scan_btn.set_label("查看兼容说明")
            radio = self.wifi_diagnostic.get("radio")
            if radio not in ("enabled", "disabled"):
                radio = None
                if self.wifi_diagnostic["available"]:
                    self.wifi_diagnostic.update(
                        title="无法确认无线开关状态", detail="请稍后刷新 NetworkManager 状态。", available=False)
            self.wifi_diagnostic_row.set_title(self.wifi_diagnostic["title"])
            self.wifi_diagnostic_row.set_subtitle(self.wifi_diagnostic["detail"])
            # NetworkManager's global radio policy can be enabled with no
            # adapter. Do not offer a connection without a usable device.
            present = self.wifi_diagnostic["present"]
            if not present:
                radio = None
            available = bool(present and self.wifi_diagnostic["available"] and radio == "enabled")
            self.loading_wifi_state = True
            self.wifi_switch.set_active(radio == "enabled")
            self.loading_wifi_state = False
            self.wifi_switch.set_sensitive(present and radio is not None)
            if not present:
                if self.wifi_diagnostic.get("hardware_detected") is True:
                    subtitle = "已检测到无线硬件，尚无可用无线接口"
                else:
                    subtitle = ("暂时无法确认无线设备"
                                if self.wifi_diagnostic.get("state") == "diagnostic_unavailable"
                                else "未检测到无线网卡")
            elif radio == "enabled" and not available:
                subtitle = "开关已打开，设备暂不可用"
            else:
                subtitle = {"enabled": "已开启，选择下方网络进行连接",
                            "disabled": "已关闭"}.get(radio, "无法读取无线开关状态")
            self.wifi_switch.set_subtitle(subtitle)
            self.wifi_repair_btn.set_visible(
                self.wifi_diagnostic.get("firmware_policy") != "unredistributable_b43"
                and self.wifi_diagnostic.get("action") != "show_usb_wifi_help")
            # A second storage-mode USB adapter must have its own help even
            # if a PCI b43 radio controls the summary or another radio works.
            usb_help = getattr(self, "wifi_usb_help_btn", None)
            if usb_help is not None:
                records = self.wifi_diagnostic.get("usb_diagnostics")
                usb_help.set_visible(
                    self.wifi_diagnostic.get("action") != "show_usb_wifi_help"
                    and isinstance(records, list)
                    and any(isinstance(item, dict) and item.get("storage_mode") is True
                            for item in records))
            # Leave the static diagnostic readable. Only stale, interactive
            # rows are disabled. Cancel stays reachable during editing.
            self.wifi_rows.set_sensitive(available or self.wifi_editor is not None
                                         or not self.wifi_connect_busy)
            self.wifi_scan_btn.set_sensitive(
                available or
                self.wifi_diagnostic.get("action") in {"compatibility_help", "show_b43_help", "show_usb_wifi_help"})
            if available:
                self.on_wifi_scan(None)
            elif not self.wifi_editor and not self.wifi_connect_busy:
                self.clear_wifi_rows()
                self.wifi_list_state_row = Adw.ActionRow()
                self.wifi_list_state_row.set_use_markup(False)
                self.wifi_list_state_row.set_title(
                    "无线网络已关闭" if radio == "disabled" else self.wifi_diagnostic["title"])
                self.wifi_list_state_row.set_subtitle(
                    "请先开启无线网络。" if radio == "disabled" else self.wifi_diagnostic["detail"])
                self.wifi_rows.append(self.wifi_list_state_row)
            return False

        run_task_async(wifi_diagnostic_snapshot, done)

    def on_wifi_repair(self, _button):
        session = self.radio_session.generation
        self.wifi_repair_btn.set_sensitive(False)
        self.wifi_repair_btn.set_label("正在修复...")

        def done(rc, _output, error):
            if not self.radio_session.accept(session) or self.network_page.get_root() is not self:
                return False
            self.wifi_repair_btn.set_sensitive(True)
            self.wifi_repair_btn.set_label("修复无线网络")
            if rc != 0:
                self.toast("无线修复未成功：%s" % (error or "授权或网络服务未返回结果。"), "error")
                self.on_wifi_status_refresh(None)
                return False
            self.toast("无线服务已重新配置，正在检查连接状态。", "info")
            self.on_wifi_status_refresh(None)
            return False

        run_capture_async(
            ["pkexec", "/usr/local/bin/ming-network-repair", "--use-wpa"],
            timeout=55, on_done=done)

    def on_bt_toggle(self, sw, _p):
        if self.loading_bt_state or self.bt_busy:
            return
        self.bt_busy = True
        sw.set_sensitive(False)
        self.bt_peers.set_sensitive(False)
        generation = self.bluetooth_probe_state.begin()
        state = "on" if sw.get_active() else "off"

        def done(rc, _output, error):
            if not self.bluetooth_probe_state.accept(generation):
                return False
            if self.network_page.get_root() is not self:
                return False
            if rc != 0:
                self.toast("蓝牙切换失败：%s" % (error or "蓝牙服务不可用"), "error")
            self.bt_busy = False
            self.refresh_bluetooth_status(expected_power=(state == "on") if rc == 0 else None)
            return False

        run_capture_async(
            ["bluetoothctl", "power", state], timeout=8, on_done=done)

    def refresh_bluetooth_status(self, expected_power=None):
        if self.bt_busy:
            return False
        while self.bt_peers.get_first_child():
            self.bt_peers.remove(self.bt_peers.get_first_child())
        self.bt_peers.set_sensitive(True)
        generation = self.bluetooth_probe_state.begin()
        self.bt_status_row.set_title("正在检测蓝牙")
        self.bt_status_row.set_subtitle("正在读取硬件、驱动、服务、rfkill 与控制器状态...")
        self.bt_switch.set_sensitive(False)
        self.bt_repair_row.set_visible(False)

        def done(status, error):
            if not self.bluetooth_probe_state.accept(generation):
                return False
            if self.network_page.get_root() is not self:
                return False
            if (not isinstance(status, dict)
                    or any(not isinstance(status.get(key), dict) for key in ("controller", "service", "rfkill"))
                    or not isinstance(status.get("hardware"), list)
                    or not isinstance(status.get("modules"), list)):
                status = None
            status = status or {
                "state": "diagnostic_unavailable", "title": "蓝牙诊断不可用",
                "detail": error or "无法读取蓝牙状态。", "hardware": [], "modules": [],
                "service": {}, "rfkill": {}, "controller": {},
            }
            state = status.get("state", "diagnostic_unavailable")
            self.bt_status_row.set_title(status.get("title") or "蓝牙状态未知")
            self.bt_status_row.set_subtitle(status.get("detail") or "蓝牙状态工具未提供原因。")
            hardware = status.get("hardware") or []
            models = [item.get("model") or item.get("id") for item in hardware]
            modules = ", ".join(status.get("modules") or []) or "未加载"
            service = status.get("service") or {}
            rfkill = status.get("rfkill") or {}
            controller = status.get("controller") or {}
            rfkill_text = ("部分被阻止" if rfkill.get("partially_blocked") else
                           "已阻止" if (rfkill.get("soft_blocked") or rfkill.get("hard_blocked")) else "未阻止")
            controller_text = controller.get("model") or controller.get("id") or "未发现"
            self.bt_detail_row.set_subtitle(
                "硬件：%s · 模块：%s · 服务：%s · rfkill：%s · 控制器：%s" % (
                    "；".join(filter(None, models)) or "未检测到", modules,
                    "运行中" if service.get("active") else "未运行", rfkill_text, controller_text))
            self.loading_bt_state = True
            self.bt_switch.set_active(bool(controller.get("powered")))
            self.loading_bt_state = False
            single_controller = controller.get("count", 1) == 1
            self.bt_switch.set_sensitive(single_controller and state in {"ready", "controller_off"})
            if expected_power is not None and (
                    state not in {"ready", "controller_off"} or controller.get("powered") != expected_power):
                self.toast("未能确认蓝牙切换，已重新读取控制器状态。", "warning")
            if state == "ready" and single_controller:
                self.show_bluetooth_peers(status.get("paired"), controller.get("id"))
            self.bt_repair_row.set_visible(bluetooth_repair_allowed(status))
            return False

        run_task_async(bluetooth_status_snapshot, done)

    def show_bluetooth_peers(self, peers, controller_id):
        if peers is None:
            self.bt_peers.append(Adw.ActionRow(title="无法读取已配对的设备，请刷新。"))
            return
        for peer in peers:
            row = Adw.ActionRow()
            row.set_use_markup(False)
            row.set_title(peer["name"])
            row.set_subtitle("已连接" if peer["connected"] else "已配对 · 未连接")
            if not peer["connected"]:
                button = Gtk.Button(label="重连", valign=Gtk.Align.CENTER)
                button.connect("clicked", self.on_bluetooth_reconnect, peer["address"], controller_id)
                row.add_suffix(button)
            self.bt_peers.append(row)

    def on_bluetooth_reconnect(self, button, address, controller_id):
        if self.bt_busy:
            return
        generation = self.bluetooth_probe_state.begin()
        self.bt_busy = True
        self.bt_peers.set_sensitive(False)
        self.bt_switch.set_sensitive(False)
        button.set_label("正在重连…")

        def done(message, error):
            if not self.bluetooth_probe_state.accept(generation) or self.network_page.get_root() is not self:
                return False
            self.bt_busy = False
            if error or message is None:
                message = "无法读取蓝牙设备，请刷新后再试。"
            self.toast(message or "蓝牙设备已连接。", "error" if message else "info")
            self.refresh_bluetooth_status()
            return False

        run_task_async(lambda: load_device_control().DeviceController().reconnect_bluetooth(
            address, controller_id), done)

    def on_bluetooth_repair(self, _button):
        if self.bt_busy:
            return
        self.bt_busy = True
        generation = self.bluetooth_probe_state.begin()
        self.bt_repair_button.set_sensitive(False)
        self.bt_repair_button.set_label("正在修复...")

        def checked(status, error):
            if not self.bluetooth_probe_state.accept(generation):
                return False
            if self.network_page.get_root() is not self:
                return False
            status = status or {"state": "diagnostic_unavailable", "rfkill": {}}
            if not bluetooth_repair_allowed(status):
                self.bt_busy = False
                self.bt_repair_button.set_label("修复蓝牙")
                self.bt_repair_button.set_sensitive(True)
                self.refresh_bluetooth_status()
                self.toast("蓝牙修复未执行：当前状态不允许此修复。", "warning")
                return False

            def done(rc, _output, repair_error):
                if not self.bluetooth_probe_state.accept(generation):
                    return False
                if self.network_page.get_root() is not self:
                    return False
                self.bt_busy = False
                self.bt_repair_button.set_label("修复蓝牙")
                self.bt_repair_button.set_sensitive(True)
                self.toast(
                    "蓝牙修复已完成，正在重新检测。" if rc == 0
                    else "蓝牙修复未成功：%s" % (
                        repair_error or "授权或修复服务失败。"),
                    "info" if rc == 0 else "error")
                self.refresh_bluetooth_status()
                return False

            run_capture_async(
                ["/usr/local/bin/ming-radio-repair", "bluetooth"], timeout=35, on_done=done)

        run_task_async(bluetooth_status_snapshot, checked)

    def clear_wifi_rows(self):
        while self.wifi_rows.get_first_child():
            self.wifi_rows.remove(self.wifi_rows.get_first_child())

    def close_wifi_editor(self):
        editor = self.wifi_editor
        if editor:
            self.wifi_editor = None
            editor.entry.set_text("")
            editor.header.remove_css_class("ming-wifi-expanded")
            editor.button.set_label("连接")
            self.wifi_rows.remove(editor.row)
            editor.button.grab_focus()

    def show_b43_firmware_help(self):
        snapshot = self.wifi_diagnostic
        supported = snapshot.get("firmware_install_app_id") == "firmware-b43-installer"
        body = snapshot.get("detail", "请按具体硬件型号检查 b43 驱动和固件。")
        if supported:
            body += ("\n\n应用商店只接受 Debian 官方签名 contrib 的 firmware-b43-installer 1:019-14。"
                     "安装器会按 Debian 维护脚本的固定 SHA512 另行获取并提取本机所需的 Broadcom 固件。"
                     "这一步需要联网，可先使用有线连接或 USB 网络共享。"
                     "在商店内需再次确认安装与系统授权；安装包完成后请重启并实际检测无线接口。")
        dialog = Adw.MessageDialog(transient_for=self, heading="Broadcom 无线兼容说明", body=body)
        dialog.add_response("cancel", "关闭")
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        if supported:
            dialog.add_response("store", "在应用商店检查安装")

            def respond(_dialog, response):
                if (response == "store" and self.wifi_diagnostic is snapshot
                        and snapshot.get("action") == "show_b43_help"
                        and snapshot.get("firmware_install_app_id") == "firmware-b43-installer"):
                    self.launch_first_available([["ming-store", "--search", "firmware-b43-installer"]],
                                                "无法打开应用商店，请检查安装状态。")

            dialog.connect("response", respond)
        dialog.present()

    def show_usb_wifi_help(self):
        snapshot = self.wifi_diagnostic
        # Do not copy USB serials, MAC/SSID, user paths, or full kernel logs.
        records = snapshot.get("usb_diagnostics")
        entries = [item for item in (records if isinstance(records, list) else [])
                   if isinstance(item, dict) and item.get("storage_mode") is True
                   and isinstance(item.get("id"), str)
                   and re.fullmatch(r"[0-9a-f]{4}:[0-9a-f]{4}", item["id"])]
        ids = sorted({item["id"] for item in entries})
        body = ("检测到 USB 免驱网卡的安装介质模式：" + "、".join(ids)
                + "。目前还没有可连接的无线接口。请核对网卡品牌、型号及硬件版本，"
                  "先使用有线连接或手机 USB 网络共享。暂勿自行弹出普通 U 盘、"
                  "安装不明驱动或禁用 Secure Boot。")
        if "a69c:5721" in ids:
            body += ("\n\n如铭牌确认为水星 UX3 V1.0，可在另一台电脑查阅水星官网驱动及适用内核；"
                     "该型号的旧版官方驱动不能直接视为当前内核可用。"
                     "请通过支持渠道提交诊断及网卡铭牌型号。")
        dialog = Adw.MessageDialog(transient_for=self, heading="USB 无线网卡兼容说明", body=body)
        dialog.add_response("cancel", "关闭")
        dialog.add_response("copy", "复制诊断")
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        if "a69c:5721" in ids:
            dialog.add_response("identify", "检查本地官方驱动包")

        def respond(_dialog, response):
            if response == "identify" and "a69c:5721" in ids:
                self.choose_local_ux3_driver(snapshot)
                return
            if response != "copy":
                return
            fields = ["USB 无线诊断", "USB ID: " + ", ".join(ids),
                      "该 USB 候选无线接口: 未建立", "状态: 安装介质模式"]
            kernel = snapshot.get("kernel_release", "")
            if isinstance(kernel, str) and re.fullmatch(r"[A-Za-z0-9.+_-]{1,100}", kernel):
                fields.append("Kernel: " + kernel)
            display = Gdk.Display.get_default()
            if display:
                display.get_clipboard().set("\n".join(fields))
                self.toast("已复制 USB 无线诊断", "info")

        dialog.connect("response", respond)
        dialog.present()

    def choose_local_ux3_driver(self, snapshot):
        records = snapshot.get("usb_diagnostics")
        if (snapshot is not self.wifi_diagnostic or not isinstance(records, list) or
                not any(isinstance(item, dict) and item.get("storage_mode") is True
                        and item.get("id") == "a69c:5721" for item in records)):
            return
        chooser = Gtk.FileChooserNative.new("选择水星 UX3 V1.0 官方驱动包", self,
                Gtk.FileChooserAction.OPEN, "检查文件", "取消")
        filter_ = Gtk.FileFilter()
        filter_.set_name("官方驱动包（ZIP/DEB）")
        filter_.add_pattern("*.zip")
        filter_.add_pattern("*.deb")
        filter_.add_pattern("*.ZIP")
        filter_.add_pattern("*.DEB")
        chooser.add_filter(filter_)

        def selected(_chooser, response):
            if response != Gtk.ResponseType.ACCEPT or snapshot is not self.wifi_diagnostic:
                chooser.destroy()
                return
            selected_file = chooser.get_file()
            path = selected_file.get_path() if selected_file else None
            chooser.destroy()

            def done(result, error):
                if snapshot is not self.wifi_diagnostic or not self.get_mapped():
                    return False
                if isinstance(result, dict) and result.get("identified"):
                    self.toast("已识别：" + result["reason"] + "。目前仅确认文件身份，尚不能安装："
                               + result["reason_installation_held"], "info")
                else:
                    self.toast((result.get("reason") if isinstance(result, dict) else
                                "无法确认文件身份。") + " 未安装任何驱动，也未改动无线网卡。", "warning")
                return False

            run_task_async(lambda: identify_local_ux3_driver(path), done)

        chooser.connect("response", selected)
        chooser.show()

    def on_wifi_scan(self, _btn):
        if self.wifi_toggle_busy:
            return False
        if self.wifi_diagnostic.get("action") == "show_usb_wifi_help":
            self.show_usb_wifi_help()
            return False
        if self.wifi_diagnostic.get("action") == "show_b43_help":
            self.show_b43_firmware_help()
            return False
        if self.wifi_diagnostic.get("action") == "compatibility_help":
            self.toast(self.wifi_diagnostic["detail"], "warning")
            return False
        if self.wifi_editor or self.wifi_connect_busy:
            if _btn:
                self.toast("请先完成或取消当前连接，再重新扫描。", "info")
            return False
        generation = self.wifi_probe_state.begin()
        self.wifi_scan_btn.set_sensitive(False)
        self.wifi_scan_btn.set_label("正在扫描...")

        def done(snapshot, task_error):
            if not self.wifi_probe_state.accept(generation):
                return False
            if self.network_page.get_root() is not self:
                return False
            self.wifi_scan_btn.set_label("重新扫描")
            self.wifi_scan_btn.set_sensitive(True)
            # The user can expand an old row while a rescan is in flight.
            # Never detach the focused entry or retarget its password.
            if self.wifi_editor or self.wifi_connect_busy:
                return False
            if not isinstance(snapshot, dict):
                snapshot = {"ok": False, "error": task_error or "无法扫描无线网络。"}
            records = snapshot.get("networks")
            fields = {"ssid", "network_id", "ifname", "signal", "band", "channel", "security", "bssid"}
            if not isinstance(records, list):
                records = []
            networks = [item for item in records
                        if isinstance(item, dict) and fields <= item.keys()]
            self.clear_wifi_rows()
            self.wifi_list_state_row = None
            if not networks:
                if snapshot.get("ok"):
                    title = "未发现可用无线网络"
                    reason = "无线网卡可用，但本次扫描没有发现可连接的网络。"
                else:
                    title = "无线扫描失败"
                    reason = snapshot.get("error") or "请检查无线网卡状态后重试。"
                self.wifi_list_state_row = Adw.ActionRow()
                self.wifi_list_state_row.set_use_markup(False)
                self.wifi_list_state_row.set_title(title)
                self.wifi_list_state_row.set_subtitle(reason)
                self.wifi_rows.append(self.wifi_list_state_row)
            for network in networks:
                ssid = network["ssid"] or "（隐藏网络）"
                bssid = network["bssid"] or "未知"
                signal = network["signal"]
                signal_text = "%s%%" % signal if signal is not None else "未知"
                security = str(network["security"] or "").strip()
                encrypted = security.upper() not in {"", "--", "NONE", "OPEN"}
                row = Adw.ActionRow()
                row.set_use_markup(False)
                row.set_title(ssid)
                row.set_subtitle("信号 %s · %s · %s" % (
                    signal_text, security if encrypted else "开放网络", network["band"] or "频段未知"))
                # 设备详情只在点击信号图标时出现。行级悬浮提示会遮住下一行的密码框。
                info = Gtk.MenuButton(has_frame=False)
                info.add_css_class("ming-signal")
                info.set_child(settings_glyph("network-wireless-symbolic", 23))
                info.update_property([Gtk.AccessibleProperty.LABEL], ["网络详细信息"])
                details = Gtk.Popover()
                details.set_position(Gtk.PositionType.TOP)
                details.set_child(Gtk.Label(label="信道 %s　接口 %s\nBSSID %s" % (
                    network["channel"] or "未知", network["ifname"] or "未知", bssid)))
                info.set_popover(details)
                row.add_prefix(info)
                if encrypted:
                    row.add_suffix(settings_glyph("changes-prevent-symbolic", 16))
                active = network.get("active") is True
                connect = Gtk.Button(label="已连接" if active else "连接", valign=Gtk.Align.CENTER)
                connect.add_css_class("flat")
                connect.set_sensitive(bool(not active and
                    network["ssid"] and network["network_id"] and network["ifname"]))
                connect.connect("clicked", self.on_wifi_connect, network)
                row.add_suffix(connect)
                row.set_activatable_widget(connect)
                self.wifi_rows.append(row)
            return False

        run_task_async(wifi_scan_snapshot, done)

    def on_wifi_connect(self, _btn, network):
        network = network if isinstance(network, dict) else {}
        if self.wifi_connect_busy:
            return False
        if self.wifi_editor:
            same = self.wifi_editor.button is _btn
            self.close_wifi_editor()
            if same:
                return False

        def restore_button():
            if _btn:
                _btn.set_sensitive(True)
                _btn.set_label("连接")

        def fail(reason_code, user_text, detail=""):
            restore_button()
            if _btn:
                _btn.set_label("连接失败")
            write_wifi_connect_event("ui_failure", network, reason_code, detail)
            self.toast(user_text, "error")

        required = ("network_id", "ssid", "ifname")
        missing = [field for field in required if not network.get(field)]
        if missing:
            fail(
                "E_WIFI_SCAN_RECORD",
                "无法连接：网络信息已经失效，请重新扫描后再试。",
                "missing scan fields: %s" % ",".join(missing))
            return False

        network_id = str(network["network_id"])
        ssid = str(network["ssid"])
        bssid = str(network.get("bssid") or "")
        ifname = str(network["ifname"])
        security = str(network.get("security") or "").strip().upper()
        encrypted = security not in {"", "--", "NONE", "OPEN"}

        def start_connect(secret=None):
            if self.wifi_connect_busy:
                return False
            generation = self.wifi_connect_state.begin()
            self.wifi_connect_busy = True
            if self.wifi_editor:
                self.wifi_editor.set_busy(True)
            if _btn:
                _btn.set_sensitive(False)
                _btn.set_label("正在连接...")

            def parse_connected(rc, output, error):
                try:
                    result = json.loads(output) if output else None
                except (TypeError, ValueError):
                    result = None
                if not isinstance(result, dict) or (rc != 0 and result.get("ok")):
                    result = {}
                self.apply_wifi_connect_result(
                    generation, ssid, bssid, result, "", _btn, network)

            try:
                command = wifi_connect_command(
                    network_id, ifname, with_secret=secret is not None)
                if secret is not None:
                    run_capture_stdin_async(
                        command, secret + "\n", timeout=55, on_done=parse_connected)
                else:
                    run_capture_async(command, timeout=55, on_done=parse_connected)
            except Exception as exc:
                self.wifi_connect_busy = False
                if self.wifi_editor:
                    _btn.set_sensitive(True)
                    _btn.set_label("收起")
                    self.wifi_editor.show_error("无法开始无线连接，请重试。")
                    write_wifi_connect_event("ui_failure", network, "E_WIFI_ASYNC_START", type(exc).__name__)
                else:
                    fail("E_WIFI_ASYNC_START", "无法开始无线连接，请重新扫描后再试。", type(exc).__name__)
                return False
            write_wifi_connect_event("connect_started", network)
            return True

        if not encrypted:
            return start_connect()

        def make_entry():
            entry = Gtk.PasswordEntry()
            entry.set_show_peek_icon(True)
            entry.set_property("placeholder-text", "请输入无线网络密码")
            return entry

        def submit(_widget):
            if self.wifi_editor is not editor or self.wifi_connect_busy:
                return
            secret = editor.entry.get_text()
            if not secret:
                editor.show_error("请输入无线网络密码。")
                return
            if len(secret) > 256 or any(c in secret for c in ("\r", "\n", "\0")):
                editor.show_error("密码过长或含有换行符，请检查后重试。")
                return
            editor.entry.set_text("")
            start_connect(secret)

        def cancel(_widget):
            if self.wifi_editor is editor and not self.wifi_connect_busy:
                self.close_wifi_editor()
                write_wifi_connect_event("cancelled", network)
                return True
            return False

        try:
            editor = WifiPasswordEditor(_btn, make_entry(), submit, cancel)
            self.wifi_rows.insert(editor.row, editor.header.get_index() + 1)
            self.wifi_editor = editor
            editor.header.add_css_class("ming-wifi-expanded")
            _btn.set_label("收起")
            editor.entry.grab_focus()
            write_wifi_connect_event("password_prompt_presented", network)
            return True
        except Exception as exc:
            if self.wifi_editor:
                self.close_wifi_editor()
            write_wifi_connect_event("inline_failure", network, "E_WIFI_INLINE", type(exc).__name__)

        # Older libadwaita builds may not provide an embeddable row.
        try:
            if callable(getattr(Adw.MessageDialog, "new", None)):
                dlg = Adw.MessageDialog.new(
                    self,
                    "连接到 %s" % ssid,
                    "请输入无线网络密码。密码只会安全传给 NetworkManager，不会写入命令参数、日志或诊断数据。",
                )
            else:
                dlg = Adw.MessageDialog(
                    transient_for=self, heading="连接到 %s" % ssid,
                    body="请输入无线网络密码。密码只会安全传给 NetworkManager，不会写入命令参数、日志或诊断数据。")
            if hasattr(dlg, "add_css_class"):
                dlg.add_css_class("ming-wifi-password-dialog")
            if (hasattr(dlg, "add_css_class")
                    and hasattr(self, "has_css_class")
                    and self.has_css_class("ming-settings-dark")):
                dlg.add_css_class("ming-wifi-password-dialog-dark")
            entry = make_entry()
            if getattr(self, "touch", None):
                actions = Gtk.Box(spacing=6)
                entry.set_hexpand(True)
                actions.append(entry)
                actions.append(self.touch.keyboard(entry))
                dlg.set_extra_child(actions)
            else:
                dlg.set_extra_child(entry)
            dlg.add_response("cancel", "取消")
            dlg.add_response("ok", "连接")
            dlg.set_response_appearance("ok", Adw.ResponseAppearance.SUGGESTED)
            dlg.set_default_response("ok")
            entry.connect("activate", lambda _entry: dlg.response("ok"))
        except Exception as exc:
            recovery = getattr(self, "show_wifi_recovery_actions", None)
            if callable(recovery):
                recovery(network)
            fail(
                "E_WIFI_DIALOG_CREATE",
                "无法显示无线密码输入框，可点击“打开网络设置”或“重新扫描”后重试。",
                type(exc).__name__)
            return False

        def on_resp(_dialog, response):
            self.wifi_connect_dialog = None
            if response != "ok":
                entry.set_text("")
                write_wifi_connect_event("cancelled", network)
                restore_button()
                return
            try:
                secret = entry.get_text()
                entry.set_text("")
                if not secret:
                    fail(
                        "E_WIFI_PASSWORD_EMPTY",
                        "该无线网络需要密码，请输入密码后再连接。")
                    return
                if len(secret) > 256 or any(c in secret for c in ("\r", "\n", "\0")):
                    fail("E_WIFI_PASSWORD_INVALID", "密码过长或含有换行符，请检查后重试。")
                    return
                start_connect(secret)
            except Exception as exc:
                try:
                    entry.set_text("")
                except Exception:
                    pass
                fail(
                    "E_WIFI_RESPONSE",
                    "无法开始无线连接，请重新扫描后再试。",
                    type(exc).__name__)

        try:
            dlg.connect("response", on_resp)
            self.wifi_connect_dialog = dlg
            dlg.present()
            write_wifi_connect_event("password_prompt_presented", network)
        except Exception as exc:
            self.wifi_connect_dialog = None
            recovery = getattr(self, "show_wifi_recovery_actions", None)
            if callable(recovery):
                recovery(network)
            fail(
                "E_WIFI_DIALOG_PRESENT",
                "无法显示无线密码输入框，可点击“打开网络设置”或“重新扫描”后重试。",
                type(exc).__name__)
            return False
        return True

    def show_wifi_recovery_actions(self, network):
        """Offer a GTK-only recovery window when libadwaita cannot present a dialog."""
        try:
            window = Gtk.Window(transient_for=self, modal=True, title="无线连接")
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
            box.set_margin_top(18)
            box.set_margin_bottom(18)
            box.set_margin_start(18)
            box.set_margin_end(18)
            box.append(Gtk.Label(label="密码输入框无法显示，请选择恢复方式。"))
            actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            retry = Gtk.Button(label="重新扫描")
            retry.connect("clicked", lambda _button: (window.close(), self.on_wifi_scan(self.wifi_scan_btn)))
            network_btn = Gtk.Button(label="打开网络设置")
            network_btn.connect("clicked", lambda _button: (window.close(), self.open_network_manager()))
            actions.append(retry)
            actions.append(network_btn)
            box.append(actions)
            window.set_child(box)
            window.present()
            self.wifi_recovery_dialog = window
        except Exception as exc:
            write_wifi_connect_event("recovery_dialog_failure", network, "E_WIFI_RECOVERY_DIALOG", type(exc).__name__)

    def open_network_manager(self):
        if self.wifi_toggle_busy or self.wifi_connect_busy or self.wifi_editor:
            self.toast("请先完成或取消当前连接。", "info")
            return False
        window = Gtk.Window(transient_for=self, modal=True, destroy_with_parent=True,
                            title="管理已保存的网络", default_width=490, default_height=420)
        session = self.radio_session.generation
        self.saved_wifi_window = window
        window.connect("hide", lambda _window: setattr(self, "saved_wifi_window", None))
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        for side in ("top", "bottom", "start", "end"):
            getattr(content, "set_margin_" + side)(16)
        window.set_child(content)
        status = Gtk.Label(xalign=0, wrap=True)
        content.append(status)
        scroll = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        rows = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        rows.add_css_class("boxed-list")
        scroll.set_child(rows)
        content.append(scroll)
        footer = Gtk.Box(spacing=8, halign=Gtk.Align.END)
        content.append(footer)
        if shutil.which("nm-connection-editor"):
            advanced = Gtk.Button(label="高级设置")
            advanced.connect("clicked", lambda _button: self.launch_first_available(
                [("nm-connection-editor",)], "高级设置不可用。"))
            footer.append(advanced)
        refresh = Gtk.Button(label="刷新")
        footer.append(refresh)

        def controller():
            return load_device_control().DeviceController()

        def perform(profile, action):
            if not self.radio_session.accept(session) or not window.get_visible() or not rows.get_sensitive():
                return
            rows.set_sensitive(False)
            footer.set_sensitive(False)
            status.set_text("正在重新连接…" if action == "connect" else "正在更新网络配置…")

            def completed(message, error):
                if not self.radio_session.accept(session):
                    return False
                if self.network_page.get_root() is self:
                    self.on_wifi_status_refresh(None)
                if window.get_visible():
                    notice = {"forget": "已忘记此网络。", "connect": "无线网络已连接。",
                              "auto": "自动连接设置已更新。"}[action]
                    reload_profiles("无法更新网络配置。" if error else message or notice)
                return False

            run_task_async(lambda: controller().change_wifi_profile(profile, action), completed)

        def confirm_forget(_button, profile):
            message = "将移除此配置和保存的密码。"
            if profile["active"]:
                message += "当前无线连接将断开。"
            dialog = Adw.MessageDialog(transient_for=window, destroy_with_parent=True,
                                       heading="忘记“%s”？" % profile["name"], body=message)
            dialog.add_response("cancel", "取消")
            dialog.add_response("forget", "忘记")
            dialog.set_close_response("cancel")
            dialog.set_default_response("cancel")
            dialog.set_response_appearance("forget", Adw.ResponseAppearance.DESTRUCTIVE)
            dialog.connect("response", lambda _dialog, response:
                           perform(profile, "forget") if response == "forget" else None)
            dialog.present()

        def reload_profiles(notice=""):
            rows.set_sensitive(False)
            footer.set_sensitive(False)
            status.set_text(notice or "正在读取已保存的网络…")

            def loaded(profiles, error):
                if not self.radio_session.accept(session) or not window.get_visible():
                    return False
                footer.set_sensitive(True)
                while rows.get_first_child():
                    rows.remove(rows.get_first_child())
                if error or profiles is None:
                    status.set_text("无法读取已保存的网络，请检查 NetworkManager。")
                    return False
                rows.set_sensitive(True)
                status.set_text(notice or ("使用保存的密码连接，或管理自动连接。" if profiles
                                           else "还没有已保存的无线网络。"))
                for profile in profiles:
                    row = Adw.ActionRow()
                    row.set_use_markup(False)
                    row.set_title(profile["name"])
                    state = "已连接" if profile["active"] else "未连接"
                    if profile.get("pending"):
                        state = "正在切换，请稍后刷新"
                    row.set_subtitle(state + " · " + profile["uuid"][:8])
                    if not profile["active"] and not profile.get("pending"):
                        connect = Gtk.Button(label="连接", valign=Gtk.Align.CENTER)
                        connect.connect("clicked", lambda _button, item: perform(item, "connect"), profile)
                        row.add_suffix(connect)
                    auto = Gtk.CheckButton(label="自动连接", active=profile["auto"])
                    auto.connect("toggled", lambda _button, item: perform(item, "auto"), profile)
                    row.add_suffix(auto)
                    forget = Gtk.Button(label="忘记", valign=Gtk.Align.CENTER)
                    forget.add_css_class("flat")
                    forget.connect("clicked", confirm_forget, profile)
                    row.add_suffix(forget)
                    rows.append(row)
                return False

            run_task_async(lambda: controller().saved_wifi_profiles(), loaded)

        refresh.connect("clicked", lambda _button: reload_profiles())
        window.present()
        reload_profiles()
        return True

    def apply_wifi_connect_result(self, generation, ssid, bssid, result, error, button=None,
                                  network=None):
        if not self.wifi_connect_state.accept(generation):
            return False
        if self.network_page.get_root() is not self:
            return False
        self.wifi_connect_busy = False
        if button:
            button.set_sensitive(True)
            button.set_label("收起" if self.wifi_editor else "连接")
        result = result if isinstance(result, dict) else {}
        success = (result.get("ok") is True and result.get("state") == "connected"
                   and result.get("network_id") == (network or {}).get("network_id")
                   and result.get("ifname") == (network or {}).get("ifname"))
        code = str(result.get("reason_code") or "")
        if not re.fullmatch(r"E_WIFI_[A-Z_]+", code):
            code = "E_WIFI_CONNECT_FAILED"
        write_wifi_connect_event(
            "connected" if success else "connect_failed", network or {"bssid": bssid},
            "OK" if success else code)
        if success:
            self.close_wifi_editor()
            self.toast("无线网络已连接。", "info")
            self.on_wifi_scan(self.wifi_scan_btn)
        else:
            message = result.get("reason_text") if result.get("ok") is False else None
            if not isinstance(message, str) or not message:
                message = "未能确认无线网络连接，请重试。"
            if self.wifi_editor:
                self.wifi_editor.show_error(message)
            else:
                self.toast("连接失败：%s" % message, "error")
        return False

    def appearance_command(self, *arguments):
        if os.path.isfile(APPEARANCE_CONTROL_HELPER):
            return [APPEARANCE_CONTROL_HELPER] + list(arguments)
        return [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                              "ming-appearance-control.py")] + list(arguments)

    def build_levels(self):
        sc, box = self.page_scroller()
        box.add_css_class("ming-detail-page")
        module = native_page_module("ming_levels27")
        self.level_controls = module.add_level_controls(box)
        sounds = Adw.PreferencesGroup(title="系统音效", description="使用当前声音输出、音量、静音和勿扰设置。")
        sounds.add(self.backend_switch_row("系统音效", "登录、通知、警告和音量调节时播放简短提示音。",
                                           "audio.system_sounds", True))
        # Optional events default off, even for an upgraded account. The
        # master switch, DND and actual route remain authoritative at playback.
        for title, subtitle, key in (
                ("截图完成", "仅截图已成功保存时播放。", "audio.sound_screenshot"),
                ("外置存储就绪", "外置存储确认挂载可用后播放，不为普通 USB 设备播放。", "audio.sound_storage_ready"),
                ("安全弹出", "外置存储确认安全弹出后播放。", "audio.sound_storage_ejected"),
                ("软件任务完成", "较长的软件安装或更新确认成功后播放。", "audio.sound_task_complete")):
            sounds.add(self.backend_switch_row(title, subtitle, key, False))
        test_row = Adw.ActionRow(title="试听提示音", subtitle="使用当前默认声音输出设备。")
        test_button = Gtk.Button(label="试听", valign=Gtk.Align.CENTER)

        def test_sound(_button):
            test_button.set_sensitive(False)

            def task():
                engine = native_sound_module()
                return engine.SoundEngine().play("test") if engine else {"status": "asset-unavailable"}

            def finished(result, error):
                messages = {
                    "played": "提示音已播放。", "disabled": "系统音效已关闭。", "dnd": "勿扰模式已开启。",
                    "muted": "当前输出已静音或音量为零。", "no-output": "暂未检测到可用声音输出。",
                    "busy": "其他提示音正在播放，请稍后重试。", "asset-unavailable": "提示音资源不可用。",
                    "runtime-unavailable": "当前桌面会话的音效服务不可用。",
                    "settings-unavailable": "无法读取当前音效设置。",
                }
                status = result.get("status") if result and not error else None
                test_row.set_subtitle(messages.get(status, "提示音播放未成功，请检查声音输出。"))
                test_button.set_sensitive(True)
                return False

            run_task_async(task, finished)

        test_button.connect("clicked", test_sound)
        test_row.add_suffix(test_button)
        sounds.add(test_row)
        box.append(sounds)
        group = Adw.PreferencesGroup(title="设备与修复")
        route = Gtk.Button(label="选择设备", valign=Gtk.Align.CENTER)
        route.connect("clicked", lambda _button: self.launch_first_available(
            [["pavucontrol","-t","3"],["pavucontrol"]], "请在高级设置中选择音频设备。"))
        group.add(self.button_row("声音输出", "查看扬声器、耳机和其他音频输出。", route))
        advanced = Gtk.Button(label="高级设置", valign=Gtk.Align.CENTER)
        advanced.connect("clicked", lambda _: self.navigate_to_page("高级设置"))
        group.add(self.button_row("通话与诊断", "选择麦克风、测试录音或修复播放。", advanced))
        box.append(group)
        return sc

    def build_energy(self):
        sc, box = self.page_scroller()
        box.add_css_class("ming-detail-page")
        self.energy_page = native_page_module("ming_energy27").EnergyPage(self, box)
        return sc

    def build_time(self):
        sc, box = self.page_scroller()
        box.add_css_class("ming-detail-page")
        module = native_page_module("ming_datetime27")
        self.clock_page = module.ClockPage(self, box, time_sync_snapshot, run_task_async,
                                            run_capture_async, TIME_SYNC_HELPER)
        return sc

    def build_appearance_pointer(self):
        sc, box = self.page_scroller()
        if self.native_shell:
            picker = native_page_module("ming_dock_layout27").build_picker(self)
            picker.add_css_class("ming-dock-choices")
            self.dock_layout_picker = picker
            box.append(picker)
            group = Adw.PreferencesGroup(title="任务栏与玻璃效果",
                description="选择自定义大小可手动调节图标。外观切换会保留固定应用。")
            group.add(self.backend_combo_row("青玉玻璃",
                "自动会根据设备降低绘制开销。完整效果使用静态磨砂与渐变，省电时可选轻量。",
                "appearance.glass", ["自动", "完整", "轻量", "不透明"], list(PRESENTATION["appearance.glass"])))
            group.add(self.backend_combo_row("显示大小", "自动根据屏幕空间选择大小。", "dock.size_mode",
                ["自动", "紧凑", "标准", "大号", "自定义"], ["auto", "compact", "normal", "large", "custom"]))
            group.add(self.backend_scale_row("自定义图标", "逻辑像素", "dock.icon_size", 32, 96, 2, 38))
            group.add(self.backend_scale_row("不透明度", "35% 至 100%", "dock.opacity", 35, 100, 1, 94))
            group.add(self.backend_switch_row("悬停放大图标",
                "鼠标移到三段式或一体式任务栏的应用上时放大。轻量、关怀或关闭动效时暂停。",
                "dock.zoom", True))
            box.append(group)
        self.appearance_loading = True
        self.appearance_controls = []
        appearance = Adw.PreferencesGroup(
            title="外观与桌面", description="设置会保存到当前用户，并在写入后读取确认。")
        box.append(appearance)

        def choice(title, values, labels, argument):
            row = Adw.ActionRow(title=title)
            dropdown = Gtk.DropDown.new_from_strings(labels)
            dropdown.connect("notify::selected", self.on_appearance_choice,
                             values, argument)
            row.add_suffix(dropdown)
            appearance.add(row)
            self.appearance_controls.append(dropdown)

        choice("主题", APPEARANCE_THEMES, ["跟随系统", "浅色", "深色"], "--theme")
        sizes = list(range(10, 25)) if self.native_shell else APPEARANCE_FONT_SIZES
        choice("字体大小", sizes, [str(value) for value in sizes], "--font-size")
        if self.native_shell:
            self.wallpaper_module = native_page_module("ming_wallpaper27")
            choice("图片位置", self.wallpaper_module.FITS, ["裁切填满", "完整适配", "原尺寸居中"], "--wallpaper-fit")
        wallpaper_group = Adw.PreferencesGroup(
            title="内置壁纸", description="选择图片即可更换当前桌面背景。" if self.native_shell
            else "点击缩略图后立即应用，并在写入后读取确认。")
        box.append(wallpaper_group)
        wallpaper_flow = Gtk.FlowBox()
        wallpaper_flow.set_selection_mode(Gtk.SelectionMode.NONE)
        wallpaper_flow.set_min_children_per_line(1)
        wallpaper_flow.set_max_children_per_line(2 if self.native_shell else 3)
        wallpaper_flow.set_column_spacing(10)
        wallpaper_flow.set_row_spacing(10)
        self.wallpaper_buttons = {}
        if self.native_shell:
            root = Path(NATIVE_WALLPAPER).parent
            self.available_wallpapers = {
                key: str(root / (key + ".png")) for key in self.wallpaper_module.COLLECTION
                if (root / (key + ".png")).is_file()}
        else:
            self.available_wallpapers = discover_builtin_wallpapers()
        wallpaper_labels = {
            "terrace": "梯田",
            "default": "默认", "light": "浅色", "dark": "深色",
            "2640": "26.4.0", "macos": "浅山",
        }
        if self.native_shell:
            wallpaper_labels = self.wallpaper_module.COLLECTION
        for key, path in self.available_wallpapers.items():
            apply_value = key if not self.native_shell and key in BUILTIN_WALLPAPERS else path
            button = Gtk.Button()
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            thumbnail = Path(path).parent / "thumbnails" / Path(path).name
            picture = Gtk.Picture.new_for_filename(str(thumbnail) if thumbnail.is_file() else path)
            picture.set_can_shrink(True)
            picture.set_size_request(144, 84)
            picture.set_content_fit(Gtk.ContentFit.COVER)
            card.append(picture)
            card.append(Gtk.Label(label=wallpaper_labels.get(key, key)))
            button.set_child(card)
            button.connect(
                "clicked", lambda _button, wallpaper=apply_value:
                self.apply_appearance(["--wallpaper", wallpaper]))
            wallpaper_flow.append(button)
            self.wallpaper_buttons[key] = button
        if self.wallpaper_buttons:
            wallpaper_group.add(wallpaper_flow)
        else:
            wallpaper_group.add(Adw.ActionRow(title="未找到内置壁纸，请选择本地图片。"))
        restore = Gtk.Button(label="恢复默认壁纸")
        default = NATIVE_WALLPAPER if self.native_shell else "default"
        restore.connect("clicked", lambda _button: self.apply_appearance(
            ["--wallpaper", default, "cover"] if self.native_shell else ["--wallpaper", default]))
        self.wallpaper_status = self.button_row("壁纸", "恢复系统默认壁纸。", restore)
        appearance.add(self.wallpaper_status)
        choose_wallpaper = Gtk.Button(label="选择本地图片")
        choose_wallpaper.connect("clicked", self.on_choose_wallpaper)
        appearance.add(self.button_row(
            "自定义壁纸", "支持 PNG 和 JPEG。导入后移除原设备仍可使用。" if self.native_shell
            else "支持静态 PNG、JPG 和 JPEG 图片，应用后会读取确认。",
            choose_wallpaper))

        if self.native_shell:
            module = native_page_module("ming_cursor27")
            theme,current = module.defaults(module.interface())
            size_options = sorted(set(module.SIZES + (current,)))
            size_labels = [str(size) for size in size_options]
            cursors = Adw.PreferencesGroup(title="指针外观",description=
                "保留鼠标速度和加速度。关怀模式会在基础大小上放大指针，部分应用重新打开后生效。")
            cursor_theme = self.backend_combo_row("样式","箭头、文本和窗口调整指针",
                "appearance.cursor_theme",["青玉","经典"],list(module.THEMES),
                1 if theme=="Adwaita" else 0)
            if theme not in module.THEMES:
                cursor_theme.set_subtitle("已保留原有的其他主题。选择后应用新样式。")
            cursors.add(cursor_theme)
            cursors.add(self.backend_combo_row("基础大小","逻辑像素","appearance.cursor_size",
                                                size_labels,size_options,size_options.index(current)))
            box.append(cursors)
        pointer = Adw.PreferencesGroup(
            title="鼠标与触控板", description="直接读取并应用设备支持的 libinput 设置；虚拟机没有指针设备时会明确提示。")
        box.append(pointer)
        self.pointer_page = sc
        self.pointer_status = Adw.ActionRow(title="指针设备", subtitle="正在读取…")
        pointer.add(self.pointer_status)
        if self.touch:
            pointer.add(touchscreen_status())
        self.pointer_switches = {}
        for title, setting in (("左手主键", "left_handed"),
                               ("自然滚动", "natural_scroll"),
                               ("轻触点击", "tap"),
                               ("打字时禁用触控板", "disable_while_typing")):
            switch = Gtk.Switch(valign=Gtk.Align.CENTER)
            switch.set_sensitive(False)
            switch.connect("notify::active", self.on_pointer_toggle, setting)
            row = Adw.ActionRow(title=title)
            row.add_suffix(switch)
            pointer.add(row)
            self.pointer_switches[setting] = switch
        if self.native_shell:
            self.appearance_groups = (appearance, wallpaper_group)
            self.refresh_native_appearance()
        else:
            GLib.idle_add(self.refresh_appearance_status)
        GLib.idle_add(self.refresh_pointer_status)
        return sc

    def refresh_native_appearance(self, arguments=None):
        self.appearance_loading = True
        for group in self.appearance_groups:
            group.set_sensitive(False)

        def done(status, error):
            if not status and arguments:
                self.toast(error or "无法保存外观设置。", "warning")
                self.refresh_native_appearance()
                return
            if not status:
                self.wallpaper_status.set_subtitle("无法读取桌面配置，请检查文件后重新打开设置。")
                self.appearance_loading = False
                for group in self.appearance_groups:
                    group.set_sensitive(True)
                return
            theme = status["theme"]
            self.style_manager.set_color_scheme({
                "dark": Adw.ColorScheme.FORCE_DARK, "light": Adw.ColorScheme.FORCE_LIGHT,
                "system": Adw.ColorScheme.DEFAULT}[theme])
            self.apply_settings_theme(theme)
            self.appearance_controls[0].set_selected(APPEARANCE_THEMES.index(theme))
            self.appearance_controls[1].set_selected(status["font_size"] - 10)
            path = status["wallpaper"]
            if not isinstance(path, str) or not path:
                path = NATIVE_WALLPAPER
            self.wallpaper_status.set_use_markup(False)
            fit = status.get("wallpaper_fit")
            modes = self.wallpaper_module.FITS
            self.appearance_controls[2].set_selected(modes.index(fit) if fit in modes else 0)
            active = next((key for key, item in self.available_wallpapers.items() if item == path), None)
            for key, button in self.wallpaper_buttons.items():
                selected = key == active
                (button.add_css_class if selected else button.remove_css_class)("suggested-action")
                button.update_state([Gtk.AccessibleState.SELECTED], [selected])
            display = self.wallpaper_module.COLLECTION.get(active, "本地图片")
            self.wallpaper_status.set_subtitle(display if os.path.isfile(path) else "图片不可用，已显示默认壁纸。")
            self.appearance_loading = False
            for group in self.appearance_groups:
                group.set_sensitive(True)

        task = (lambda: save_native_appearance(*arguments)) if arguments else native_appearance
        run_task_async(task, done)

    def refresh_appearance_status(self):
        def done(rc, output, error):
            try:
                status = json.loads(output) if rc == 0 else {}
            except (TypeError, ValueError):
                status = {}
            if (rc != 0 or not isinstance(status, dict)
                    or status.get("theme") not in APPEARANCE_THEMES
                    or status.get("font_size") not in APPEARANCE_FONT_SIZES
                    or status.get("wallpaper") not in APPEARANCE_WALLPAPERS):
                self.appearance_loading = False
                self.toast(error or "无法读取外观设置。", "warning")
                return False
            values = [status.get("theme", "system"), status.get("font_size", 11),
                      status.get("wallpaper", "default")]
            if values[0] == "dark":
                self.style_manager.set_color_scheme(Adw.ColorScheme.FORCE_DARK)
            elif values[0] == "light":
                self.style_manager.set_color_scheme(Adw.ColorScheme.FORCE_LIGHT)
            else:
                self.style_manager.set_color_scheme(Adw.ColorScheme.DEFAULT)
            self.apply_settings_theme(values[0])
            for control, value, choices in zip(
                    self.appearance_controls, values,
                    (APPEARANCE_THEMES, APPEARANCE_FONT_SIZES, APPEARANCE_WALLPAPERS)):
                self.appearance_loading = True
                control.set_selected(choices.index(value) if value in choices else 0)
            self.appearance_loading = False
            return False
        run_capture_async(self.appearance_command("status", "--json"), timeout=8, on_done=done)
        return False

    def on_appearance_choice(self, widget, _param, values, argument):
        if self.appearance_loading:
            return
        selected = min(widget.get_selected(), len(values) - 1)
        self.apply_appearance([argument, str(values[selected])])

    def apply_appearance(self, arguments):
        if self.native_shell:
            self.refresh_native_appearance(arguments)
            return
        self.appearance_loading = True
        def done(rc, output, error):
            if rc != 0:
                self.toast(error or output or "外观设置未能应用，已恢复上次有效配置。", "warning")
            self.refresh_appearance_status()
            return False
        run_capture_async(self.appearance_command("apply", *arguments, "--json"),
                          timeout=15, on_done=done)

    @staticmethod
    def wallpaper_file_filter():
        image_filter = Gtk.FileFilter()
        image_filter.set_name("PNG 或 JPEG 图片")
        for pattern in ("*.png", "*.jpg", "*.jpeg", "*.PNG", "*.JPG", "*.JPEG"):
            image_filter.add_pattern(pattern)
        return image_filter

    def on_choose_wallpaper(self, _button):
        image_filter = self.wallpaper_file_filter()
        if hasattr(Gtk, "FileDialog"):
            dialog = Gtk.FileDialog(title="选择壁纸")
            filters = Gio.ListStore.new(Gtk.FileFilter)
            filters.append(image_filter)
            dialog.set_filters(filters)
            dialog.open(self, None, self.on_wallpaper_file_dialog_done)
            return
        dialog = Gtk.FileChooserNative.new(
            "选择壁纸", self, Gtk.FileChooserAction.OPEN, "选择", "取消")
        dialog.add_filter(image_filter)
        dialog.connect("response", self.on_wallpaper_file_chooser_response)
        dialog.show()

    def on_wallpaper_file_dialog_done(self, dialog, result):
        try:
            selected = dialog.open_finish(result)
        except GLib.Error:
            return
        self.import_custom_wallpaper(selected.get_path() if selected else "")

    def on_wallpaper_file_chooser_response(self, dialog, response):
        selected = dialog.get_file() if response == Gtk.ResponseType.ACCEPT else None
        dialog.destroy()
        if selected:
            self.import_custom_wallpaper(selected.get_path())

    def import_custom_wallpaper(self, path):
        path = str(path or "")
        if self.native_shell:
            if not path:
                self.toast("请选择一张本地图片。", "warning")
                return
            module = self.wallpaper_module
            def finished(prepared, error):
                if not self.get_visible():
                    return
                if not prepared:
                    self.toast(error or "图片无法读取。", "warning")
                    return
                module.preview(self, path, prepared,
                               lambda *values: self.apply_appearance(["--wallpaper", *values]))
            run_task_async(lambda: module.prepare(path), finished)
            return
        if (not os.path.isfile(path)
                or os.path.splitext(path)[1].lower() not in WALLPAPER_IMAGE_SUFFIXES):
            self.toast("请选择可读取的 PNG、JPG 或 JPEG 图片。", "warning")
            return
        self.appearance_loading = True

        def done(rc, output, error):
            if rc != 0:
                self.toast(error or output or "自定义壁纸未能应用。", "warning")
            else:
                try:
                    readback = json.loads(output)
                except (TypeError, ValueError):
                    readback = {}
                if not isinstance(readback, dict) or not readback.get("wallpaper"):
                    self.toast("壁纸已导入，但状态读回失败。", "warning")
                else:
                    self.toast("自定义壁纸已应用。", "info")
            self.refresh_appearance_status()
            return False

        run_capture_async(
            self.appearance_command("import-wallpaper", path, "--json"),
            timeout=20, on_done=done)

    def refresh_pointer_status(self):
        generation = self.pointer_probe_state.begin()

        def done(snapshot, error):
            if not self.pointer_probe_state.accept(generation):
                return False
            if self.pointer_page.get_root() is not self:
                return False
            snapshot = snapshot or {"devices": [], "error": error or "指针设备读取失败。"}
            devices = snapshot.get("devices") or []
            self.pointer_status.set_subtitle(
                " · ".join(item.get("name", "未知设备") for item in devices)
                or snapshot.get("error") or "未检测到指针设备。")
            self.pointer_snapshot = snapshot
            for setting, switch in self.pointer_switches.items():
                values = [pointer_property_value(item.get("properties"), setting)
                          for item in devices]
                values = [value for value in values if value is not None]
                switch.set_sensitive(bool(values))
                self.pointer_loading = True
                if values:
                    switch.set_active(all(value == 1 for value in values))
                self.pointer_loading = False
            return False

        run_task_async(pointer_device_snapshot, done)
        return False

    def on_pointer_toggle(self, switch, _param, setting):
        if getattr(self, "pointer_loading", False):
            return
        devices = list(getattr(self, "pointer_snapshot", {}).get("devices", []))
        value = int(switch.get_active())
        generations = {(device["id"], setting): self.pointer_mutations.begin(
            (device["id"], setting)) for device in devices}

        def apply_all():
            results = []
            for device in devices:
                key = (device["id"], setting)
                result = self.pointer_mutations.apply(
                    key, generations[key],
                    lambda target=device: set_pointer_property(target["id"], setting, value))
                if result is not None:
                    results.append(result)
            return results

        def done(results, error):
            failure = next((result for result in (results or []) if not result.get("ok")), None)
            if failure or error:
                self.toast((failure or {}).get("error") or error, "warning")
            self.refresh_pointer_status()
            return False

        run_task_async(apply_all, done)

    # ---- 3. 存储可视化（合并后空间使用率） ----
    def build_storage(self):
        sc, box = self.page_scroller()
        grp = Adw.PreferencesGroup(title="存储空间",
                                   description="按文件系统显示用量。打开「我的存储」可浏览个人文件和外接设备。")
        box.append(grp)
        if self.native_shell:
            self.add_tool(grp, "我的存储", "浏览文件和各个磁盘位置。", "ming-files")
            self.add_tool(grp, "磁盘与保存位置", "检测内置盘、Windows 数据分区和移动设备。", "ming-storage-plan")

        # 读取 P2 写下的合并盘信息；回退到 / 的 df
        info = {}
        try:
            with open("/run/ming-os/storage-info") as f:
                for line in f:
                    if "=" in line:
                        k, v = line.strip().split("=", 1)
                        info[k] = v
        except Exception:
            pass

        targets = []
        if info.get("data_mount"):
            targets.append(("合并数据空间", info["data_mount"]))
        targets.append(("系统空间", "/"))
        targets.append(("主目录", HOME))

        seen = set()
        for label, path in targets:
            try:
                device = os.stat(path).st_dev
                if device in seen:
                    continue
                st = shutil.disk_usage(path)
                seen.add(device)
                used = st.used; total = st.total
            except Exception:
                continue
            frac = (used / total) if total else 0
            row = Adw.ActionRow(title=label,
                                subtitle="%s / %s 已用" % (self._hsize(used), self._hsize(total)))
            bar = Gtk.ProgressBar()
            bar.set_fraction(frac)
            bar.set_valign(Gtk.Align.CENTER)
            bar.set_size_request(200, -1)
            if frac > 0.9:
                bar.add_css_class("error")
            row.add_suffix(bar)
            grp.add(row)

        refresh = Gtk.Button(label="刷新")
        refresh.set_margin_top(12)
        refresh.connect("clicked", lambda _b: self.refresh_storage_partitions())
        box.append(refresh)

        partition_group = Adw.PreferencesGroup(
            title="本机分区", description="只读显示磁盘和分区状态，不会自动挂载、格式化或修改启动配置。")
        self.storage_partition_group = partition_group
        self.storage_partition_status = Adw.ActionRow(
            title="正在读取", subtitle="正在读取本机磁盘清单…")
        partition_group.add(self.storage_partition_status)
        self.storage_partition_rows = []
        self.storage_partition_probe_state = GenerationState()
        box.append(partition_group)
        self.refresh_storage_partitions()
        return sc

    def refresh_storage_partitions(self):
        generation = self.storage_partition_probe_state.begin()

        def done(snapshot, error):
            if not self.storage_partition_probe_state.accept(generation):
                return False
            if self.storage_partition_group.get_root() is not self:
                return False
            for row in self.storage_partition_rows:
                self.storage_partition_group.remove(row)
            self.storage_partition_rows = []
            snapshot = snapshot or {"ok": False, "error": error or "无法读取本机分区。"}
            if not snapshot.get("ok"):
                self.storage_partition_status.set_title("分区清单不可用")
                self.storage_partition_status.set_subtitle(snapshot.get("error") or "无法读取本机分区。")
                return False
            partitions = snapshot.get("partitions") or []
            self.storage_partition_status.set_title("已读取 %d 个本机设备" % len(partitions))
            self.storage_partition_status.set_subtitle(
                "仅显示本地磁盘与分区；虚拟、光盘和压缩设备已隐藏。")
            for item in partitions:
                path = str(item.get("path") or "未知设备")
                state = "已挂载" if item.get("state") == "mounted" else "未挂载"
                mountpoints = ", ".join(item.get("mountpoints") or []) or "无挂载点"
                fstype = str(item.get("fstype") or "未知文件系统")
                size = self._hsize(int(item.get("size") or 0))
                row = Adw.ActionRow(
                    title="%s · %s" % (path, state),
                    subtitle="%s · %s · %s" % (fstype, size, mountpoints))
                self.storage_partition_group.add(row)
                self.storage_partition_rows.append(row)
            return False

        run_task_async(storage_partition_snapshot, done)
        return False

    def _hsize(self, n):
        for unit in ["B", "KB", "MB", "GB", "TB"]:
            if n < 1024:
                return "%.0f %s" % (n, unit) if unit == "B" else "%.1f %s" % (n, unit)
            n /= 1024
        return "%.1f PB" % n

    # ---- 4. 统一更新流程（检查后按服务端类型自动执行） ----
    def build_update(self):
        sc, box = self.page_scroller()
        cur = "未知"
        try:
            with open("/etc/os-release", encoding="utf-8") as handle:
                for line in handle:
                    if line.startswith("VERSION_ID="):
                        cur = line.split("=", 1)[1].strip().strip('"')
        except OSError:
            pass

        # Use the installed wallpaper and the same lightweight layout when
        # previewing the real GTK page from the source tree.
        assets = Path(__file__).resolve().parent
        theme = assets / "ming-update-art27/update.css"
        if not theme.is_file():
            theme = Path("/usr/local/lib/ming-os/ming-update-art27/update.css")
        terrace = Path("/usr/share/backgrounds/ming/terrace.png")
        if not terrace.is_file():
            terrace = assets.parent / "desktop/design/wallpapers/terrace.png"
        if theme.is_file():
            art = 'url("%s")' % terrace.as_uri() if terrace.is_file() else "none"
            provider = Gtk.CssProvider()
            provider.load_from_data(theme.read_text(encoding="utf-8").replace("__TERRACE__", art).encode())
            Gtk.StyleContext.add_provider_for_display(
                self.get_display(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)

        def text(label, style=None):
            value = Gtk.Label(label=label, xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
            if style:
                value.add_css_class(style)
            return value

        def section(title):
            line = Gtk.Box(spacing=12, margin_top=4)
            heading = text(title, "ming-update-section")
            heading.set_hexpand(True)
            line.append(heading)
            return line

        def row(glyph, title, subtitle):
            item = Gtk.Box(spacing=15, margin_top=13, margin_bottom=13)
            icon = settings_glyph(glyph, size=21, color="#087459")
            icon.add_css_class("update-glyph")
            item.append(icon)
            lines = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, hexpand=True)
            lines.append(text(title, "row-heading"))
            lines.append(text(subtitle, "row-subtitle"))
            item.append(lines)
            return item

        self.update_current_version = cur
        self.update_action_state = "check"
        self.update_manifest_path = ""
        self.update_manifest_sha256 = ""

        logo = Gtk.Picture.new_for_filename(MING_LOGO_PATH)
        logo.set_content_fit(Gtk.ContentFit.CONTAIN)
        logo.set_size_request(48, 28)
        logo.set_visible(Path(MING_LOGO_PATH).is_file())
        logo.add_css_class("ming-update-logo")
        slogan = text("草木不争高，争的是生生不息。", "dim-label")
        slogan.add_css_class("ming-update-slogan")

        cover = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=9)
        cover.add_css_class("ming-update-cover")
        box.append(cover)
        if Path("/run/ming-private-login/seat.conf").is_file():
            box.append(text("尚未设置本机密码。可以查看更新，请先在「Ming 账户」设置密码再安装。", "row-subtitle"))
        badge = Gtk.Box(spacing=8)
        badge.append(settings_glyph("software-update-available-symbolic", 18, "#078263"))
        badge_text = text("当前系统", "badge")
        badge.append(badge_text)
        edition = text("青岚流光")
        edition.set_hexpand(True)
        edition.set_halign(Gtk.Align.END)
        badge.append(edition)
        cover.append(badge)
        version = text("Ming OS " + cur, "version")
        cover.append(version)
        metadata = text("")
        metadata.set_visible(False)
        cover.append(metadata)
        self.update_action_button = Gtk.Button(label="检查更新")
        self.update_action_button.add_css_class("suggested-action")
        self.update_action_button.set_halign(Gtk.Align.START)
        self.update_action_button.connect("clicked", self.on_update_action)
        cover.append(self.update_action_button)

        self.update_status = text("正在读取本机更新状态…")
        self.update_status.set_selectable(True)
        box.append(self.update_status)
        self.update_bar = Gtk.ProgressBar(show_text=True, visible=False)
        box.append(self.update_bar)
        self.update_hybrid_cancel = None
        self.update_hybrid_prepared_sha = ""
        self.update_hybrid_seen_sha = ""
        self.update_hybrid_cancel_button = Gtk.Button(label="取消下载", visible=False, halign=Gtk.Align.START)
        self.update_hybrid_cancel_button.connect("clicked", self.cancel_hybrid_download)
        box.append(self.update_hybrid_cancel_button)

        notes_heading = section("本次更新")
        box.append(notes_heading)
        details = Gtk.ToggleButton(label="完整说明  ›", css_classes=["flat", "ming-update-link"])
        notes_heading.append(details)
        preview = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, css_classes=["ming-update-box"])
        box.append(preview)
        full = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.update_detail = text("")
        self.update_detail.set_selectable(True)
        full.append(self.update_detail)
        box.append(full)
        safety = text("更新后不会自动重启。需要重启时，请先保存工作，再从电源菜单操作。")
        safety.set_visible(False)
        box.append(safety)

        def toggle_details(button):
            expanded = button.get_active()
            full.set_visible(expanded)
            preview.set_visible(not expanded)
            button.set_label("收起说明  ‹" if expanded else "完整说明  ›")

        details.connect("toggled", toggle_details)
        notes_heading.set_visible(False)
        preview.set_visible(False)
        full.set_visible(False)
        box.append(section("更新选项"))
        options = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, css_classes=["ming-update-box"])
        box.append(options)
        source = text("正在读取…", "row-subtitle")
        source_row = row("view-refresh-symbolic", "上次检查", "从已配置的更新源获取系统更新。")
        source.set_valign(Gtk.Align.CENTER)
        source_row.append(source)
        options.append(source_row)
        hybrid_row = row("view-refresh-symbolic", "种子加速（可选）",
                         "自动比较官网和种子实测速率，断线时切换续传。可能公开 IP 并上传已校验分片，"
                         "完成即停止。关闭后只用 HTTPS。")
        self.update_hybrid_switch = Gtk.Switch(active=False, valign=Gtk.Align.CENTER, sensitive=False)
        self.update_hybrid_switch.connect("notify::active", self.on_hybrid_option)
        hybrid_row.append(self.update_hybrid_switch)
        options.append(hybrid_row)
        hybrid_rate = row("network-wireless-symbolic", "上传限速", "只对此次明确启用的前台种子下载有效。")
        self.update_hybrid_limit = Gtk.DropDown.new_from_strings(["64 KiB/s", "128 KiB/s", "256 KiB/s", "512 KiB/s"])
        self.update_hybrid_limit.set_selected(1)
        self.update_hybrid_limit.set_sensitive(False)
        hybrid_rate.append(self.update_hybrid_limit)
        options.append(hybrid_rate)
        if os.access("/usr/local/bin/ming-updates", os.X_OK):
            center = row("software-update-available-symbolic", "应用更新与提醒", "单独更新应用，管理定时检查和桌面通知。")
            open_center = Gtk.Button(label="打开更新中心", valign=Gtk.Align.CENTER)
            open_center.connect("clicked", lambda *_: self.launch_first_available(
                [["/usr/local/bin/ming-updates"]], "无法打开更新中心。"))
            center.append(open_center)
            options.append(center)
        options.append(Gtk.Separator())
        options.append(row("security-high-symbolic", "更新验证",
                           "安装前会检查更新签名和版本。需要备份时，请按提示连接备份盘。"))

        # Decorate the page's existing status renderer. It alone decides
        # whether the manifest, version and backup conditions allow applying.
        apply_status = self.apply_update_status

        def show_status(status):
            apply_status(status)
            status = status or {}
            current = str(status.get("current_version") or cur)
            target = str(status.get("new_version") or "")
            ready = self.update_action_state == "apply"
            hybrid_ready = ready and status.get("update_type") == "major"
            if self.update_hybrid_seen_sha != self.update_manifest_sha256:
                self.update_hybrid_prepared_sha = ""
                self.update_hybrid_seen_sha = self.update_manifest_sha256
                self.update_hybrid_switch.set_active(False)
            self.update_hybrid_switch.set_sensitive(hybrid_ready and self.update_hybrid_cancel is None)
            if not hybrid_ready:
                self.update_hybrid_switch.set_active(False)
            self.on_hybrid_option()
            staged = self.update_action_state == "reboot"
            source_name = {"production": "生产服务器", "github": "GitHub", "gitee": "Gitee"}.get(
                status.get("source"), "")
            checked = str(status.get("last_check") or "").replace("T", " ")[:16]
            source.set_text("  ·  ".join(part for part in (source_name, checked) if part) or "暂无记录")
            badge_text.set_text("发现新版本" if ready else "已准备重启" if staged else "当前系统")
            shown = target if target and (ready or staged) else current
            version.set_text("Ming OS " + shown)
            edition.set_visible(shown.startswith("27."))
            metadata.set_text("当前版本 " + current + ("    ·    来源 " + source_name if source_name else ""))
            metadata.set_visible(ready or staged)
            safety.set_text("大版本更新会保留个人文件和配置。另装的系统软件可能需要重新安装。"
                            "可在应用商店的“已安装”页查看找回建议。更新前请保存工作并备份重要文件。"
                            if status.get("update_type") == "major" else
                            "更新后不会自动重启。需要重启时，请先保存工作，再从电源菜单操作。")
            safety.set_visible(ready)
            self.update_status.set_visible(not ready)
            if not any((checked, source_name, status.get("available"), status.get("error"),
                        status.get("action") in ("blocked", "reboot"))):
                self.update_status.set_text("尚无检查记录。点击“检查更新”查看是否有新版本。")

            # Major upgrades and blocked installations always display the
            # original, unabridged backup or installation-mode explanation.
            show = self.update_detail.get_visible()
            essential = status.get("update_type") == "major" or status.get("action") == "blocked"
            notes_heading.set_visible(show)
            details.set_visible(show and not essential)
            details.set_active(False)
            full.set_visible(show and essential)
            preview.set_visible(show and not essential)
            while preview.get_first_child():
                preview.remove(preview.get_first_child())
            if show and not essential:
                lines = [line.strip() for line in str(status.get("release_notes") or "").splitlines()
                         if line.strip()]
                for index, line in enumerate((lines or ["暂无更新说明。"])[:2]):
                    if index:
                        preview.append(Gtk.Separator())
                    title, sep, body = line.partition("：")
                    if not sep or not body or len(title) > 20:
                        title, body = "更新说明" if not index else "其他改进", line
                    glyph = {"无线网络": "network-wireless-symbolic", "安全": "security-high-symbolic",
                             "存储": "drive-harddisk-symbolic", "应用商店": "view-grid-symbolic"}.get(
                                 title, "software-update-available-symbolic")
                    preview.append(row(glyph, title, body[:120] + ("…" if len(body) > 120 else "")))

        self.apply_update_status = show_status
        # Progress messages and command failures must always be visible, even
        # when the previous status was summarized by the version banner.
        self.update_status.connect("notify::label", lambda label, _: label.set_visible(True))

        offline = Adw.PreferencesGroup(
            title="离线更新",
            description="在线更新不可用时，可从本地文件夹或 U 盘选择官方签名的 .ming-ota 更新包。不接受普通 ISO。切换系统版本后，另装的系统软件可能需要重新安装。")
        offline.add_css_class("ming-wifi-group")
        box.append(offline)
        self.offline_bundle_path = ""
        self.offline_bundle_sha256 = ""
        self.offline_generation = 0
        self.offline_chooser = None
        self.offline_cancel = None
        self.offline_installing = False
        self.offline_update_status = Adw.ActionRow(
            title="选择离线更新包", subtitle="验证时只读取文件。确认并授权后才会安装。")
        self.offline_update_status.set_use_markup(False)
        offline.add(self.offline_update_status)
        offline_actions = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, column_spacing=8,
                                      min_children_per_line=1, max_children_per_line=3)
        offline_actions.set_halign(Gtk.Align.FILL)
        offline_actions.set_hexpand(True)
        self.offline_scan_button = Gtk.Button(label="扫描 U 盘")
        self.offline_scan_button.connect("clicked", self.on_offline_scan)
        self.offline_choose_button = Gtk.Button(label="选择更新包…")
        self.offline_choose_button.connect("clicked", self.on_offline_choose)
        offline_actions.append(self.offline_choose_button)
        self.offline_stage_button = Gtk.Button(label="安装离线更新")
        self.offline_stage_button.add_css_class("suggested-action")
        self.offline_stage_button.set_sensitive(False)
        self.offline_stage_button.connect("clicked", self.on_offline_stage)
        offline_actions.append(self.offline_scan_button)
        offline_actions.append(self.offline_stage_button)
        self.offline_reboot_button = Gtk.Button(label="立即重启")
        self.offline_reboot_button.set_visible(False)
        self.offline_reboot_button.set_sensitive(False)
        self.offline_reboot_button.connect("clicked", self.on_offline_reboot)
        offline_actions.append(self.offline_reboot_button)
        box.append(offline_actions)
        brand = Gtk.Box(spacing=10, halign=Gtk.Align.CENTER, margin_top=8)
        brand.append(logo)
        brand.append(slogan)
        box.append(brand)

        GLib.idle_add(self.refresh_update_status)
        GLib.idle_add(self.refresh_offline_status)
        return sc

    def refresh_offline_status(self):
        generation = self.offline_generation
        def done(rc, output, error):
            if generation != self.offline_generation or self.offline_installing:
                return False
            try:
                result = json.loads(output or "{}")
            except (TypeError, ValueError):
                result = {}
            if rc == 0 and result.get("status") == "staged":
                self.offline_update_status.set_title(
                    "离线更新已暂存：Ming OS %s" % result.get("version", "未知"))
                self.offline_update_status.set_subtitle(
                    "构建 %s 已写入非活动系统；重启后由健康检查确认，失败时自动回滚。" %
                    result.get("build_id", "未知"))
                self.offline_reboot_button.set_visible(True)
                self.offline_reboot_button.set_sensitive(True)
                self.offline_scan_button.set_sensitive(False)
                self.offline_choose_button.set_sensitive(False)
            elif rc != 0:
                self.offline_update_status.set_title("离线暂存状态异常")
                self.offline_update_status.set_subtitle(
                    str(result.get("error") or error or "请重新扫描更新介质。"))
            return False

        run_capture_async(["ming-update", "offline-status", "--json"], timeout=10, on_done=done)
        return False

    def on_offline_reboot(self, _button):
        self.offline_reboot_button.set_sensitive(False)
        self.offline_update_status.set_subtitle("正在请求系统重启…")

        def done(rc, output, error):
            if rc != 0:
                self.offline_update_status.set_subtitle(
                    error or output or "重启未成功，请通过电源菜单手动重启。")
                self.offline_reboot_button.set_sensitive(True)
            return False

        run_capture_async(["pkexec", "systemctl", "reboot"], timeout=15, on_done=done)

    def on_offline_choose(self, _button):
        if self.offline_installing or self.offline_chooser is not None:
            return
        dialog = Gtk.FileChooserNative.new(
            "选择离线更新包", self, Gtk.FileChooserAction.OPEN, "验证", "取消")
        file_filter = Gtk.FileFilter()
        file_filter.set_name("Ming OS 离线更新包 (.ming-ota)")
        file_filter.add_pattern("*.ming-ota")
        dialog.add_filter(file_filter)
        # GtkNativeDialog is not a toplevel window. Retain the controller
        # until its asynchronous response, including with a portal backend.
        self.offline_chooser = dialog
        def selected(chooser, response):
            if self.offline_chooser is not chooser:
                return
            self.offline_chooser = None
            file = chooser.get_file() if response == Gtk.ResponseType.ACCEPT else None
            chooser.destroy()
            if file:
                self.on_offline_scan(None, file.get_path() or "")
        dialog.connect("response", selected)
        dialog.show()

    def on_offline_scan(self, _button, selected=None):
        if self.offline_installing:
            return
        self.offline_generation += 1
        generation = self.offline_generation
        self.offline_bundle_path = ""
        self.offline_bundle_sha256 = ""
        self.offline_stage_button.set_sensitive(False)
        if self.offline_cancel is not None:
            self.offline_cancel()
            self.offline_cancel = None
            self.offline_scan_button.set_label("扫描 U 盘")
            self.offline_choose_button.set_sensitive(True)
            self.offline_update_status.set_title("已取消验证")
            self.offline_update_status.set_subtitle("未开始安装。")
            return
        self.offline_update_status.set_title("正在扫描可移动介质")
        self.offline_update_status.set_subtitle("只读取 .ming-ota 文件。")

        def scan_result(candidates, scan_error):
            if generation != self.offline_generation:
                return False
            if scan_error or not candidates or len(candidates) != 1:
                self.offline_update_status.set_title(
                    "找到多个更新包" if candidates else "未发现离线更新包")
                self.offline_update_status.set_subtitle(
                    "请点击“选择更新包…”指定本地文件夹或 U 盘中的 .ming-ota 文件。")
                return False
            path = str(candidates[0])
            self.offline_update_status.set_title("正在验证官方签名和镜像内容")
            self.offline_update_status.set_subtitle(path)
            self.offline_choose_button.set_sensitive(False)
            self.offline_scan_button.set_label("取消验证")
            last = []
            def line(message):
                last[:] = [message]
            def done(rc):
                if generation != self.offline_generation:
                    return
                self.offline_cancel = None
                self.offline_scan_button.set_label("扫描 U 盘")
                self.offline_choose_button.set_sensitive(True)
                try:
                    result = json.loads(last[-1]) if last else {}
                    digest = result.get("bundle_sha256", "")
                    verified = (rc == 0 and result.get("ok") is True
                                and result.get("signature_verified") is True
                                and re.fullmatch(r"[a-f0-9]{64}", digest)
                                and result["path"] == path)
                    if verified:
                        details = ("%s → %s · %s\n%s\n暂存需要 %.2f GiB（含安全余量），可用 %.2f GiB。"
                                   % (result["base_version"], result["version"], result["build_id"], path,
                                      result["staging_required_bytes"] / 2**30,
                                      result["staging_available_bytes"] / 2**30))
                except (KeyError, TypeError, ValueError, AttributeError):
                    result, verified = {}, False
                if not verified:
                    self.offline_update_status.set_title("离线更新包不可用")
                    self.offline_update_status.set_subtitle(offline_update_error(result))
                    return
                self.offline_update_status.set_subtitle(details)
                if result.get("space_ok") is not True:
                    self.offline_update_status.set_title("签名已验证，暂存空间不足")
                    return
                self.offline_bundle_path = path
                self.offline_bundle_sha256 = digest
                self.offline_version = result["version"]
                self.offline_update_status.set_title("已验证官方更新 · Ming OS " + self.offline_version)
                self.offline_stage_button.set_sensitive(True)

            self.offline_cancel = run_hybrid_async(
                ["/usr/local/bin/ming-update", "offline-scan", "--json", path], on_line=line, on_done=done)
            return False

        if selected is None:
            run_task_async(offline_bundle_candidates, scan_result)
        else:
            scan_result([selected] if selected else [], None)

    def on_offline_stage(self, _button):
        if self.offline_installing or not self.offline_bundle_path or not self.offline_bundle_sha256:
            return
        path, digest = self.offline_bundle_path, self.offline_bundle_sha256
        generation = self.offline_generation
        dialog = Adw.MessageDialog(transient_for=self,
            heading="安装 Ming OS %s？" % self.offline_version,
            body=("%s\n更新包 SHA256 前 16 位 · %s\n\n授权后将重新验证并写入备用系统槽。"
                  "请保持介质连接，不要关机。安装后由你选择重启时间。" % (path, digest[:16])))
        dialog.add_response("cancel", "取消")
        dialog.add_response("install", "确认安装")
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")

        def respond(_dialog, choice):
            if (choice != "install" or self.offline_installing or generation != self.offline_generation
                    or (path, digest) != (self.offline_bundle_path, self.offline_bundle_sha256)):
                return
            self.offline_generation += 1
            self.offline_installing = True
            self.offline_stage_button.set_sensitive(False)
            self.offline_choose_button.set_sensitive(False)
            self.offline_scan_button.set_sensitive(False)
            self.offline_update_status.set_title("正在授权并安装离线更新")
            self.offline_update_status.set_subtitle("请保持介质连接。完成后不会自动重启。")
            # Closing a dialog must not kill a privileged writer mid-transaction.
            run_capture_async([
                "/usr/bin/pkexec", "/usr/local/bin/ming-update", "offline-stage", "--json", path,
                "--sha256", digest,
            ], timeout=None, on_done=done)

        def done(rc, output, error):
            self.offline_installing = False
            self.offline_bundle_path = self.offline_bundle_sha256 = ""
            try:
                result = json.loads(output or "{}")
            except (TypeError, ValueError):
                result = {}
            if (rc == 0 and result.get("ok") and result.get("status") == "staged"
                    and result.get("bundle_sha256") == digest):
                self.offline_update_status.set_title("离线更新已暂存")
                self.offline_update_status.set_subtitle("已写入备用系统，重启后由健康检查确认。")
                self.offline_reboot_button.set_visible(True)
                self.offline_reboot_button.set_sensitive(True)
            else:
                self.offline_update_status.set_title("未授权安装" if rc in (126, 127) else "未能确认安装完成")
                self.offline_update_status.set_subtitle(
                    "未开始安装。" if rc in (126, 127) else offline_update_error(result, error))
                self.offline_choose_button.set_sensitive(True)
                self.offline_scan_button.set_sensitive(True)
                self.refresh_offline_status()
            return False

        dialog.connect("response", respond)
        dialog.present()

    @staticmethod
    def _update_status_payload(rc, output, error):
        try:
            payload = json.loads(output) if output else {}
        except (TypeError, ValueError):
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        if rc != 0 and not payload:
            payload["error"] = error or output or "无法读取更新状态。"
        return payload

    def refresh_update_status(self):
        if not hasattr(self, "update_action_button"):
            return False

        def done(rc, output, error):
            self.apply_update_status(self._update_status_payload(rc, output, error))
            return False

        run_capture_async(["ming-update", "status", "--json"], timeout=8, on_done=done)
        return False

    def apply_update_status(self, status):
        status = status or {}
        action = str(status.get("action") or "check")
        available = bool(status.get("available"))
        ready = bool(status.get("ready"))
        version = str(status.get("new_version") or "")
        notes = str(status.get("release_notes") or "")
        update_type = str(status.get("update_type") or "")
        error = str(status.get("error") or "")
        source = {"gitee": "Gitee", "github": "GitHub", "production": "生产服务器"}.get(status.get("source"))
        source_label = " · 来源 %s" % source if source else ""
        manifest_path = str(status.get("manifest_path") or "")
        manifest_sha256 = str(status.get("manifest_sha256") or "")
        home_preservation = status.get("home_preservation")
        home_preservation = home_preservation if isinstance(home_preservation, dict) else {}
        preservation_ready = bool(home_preservation.get("ready"))
        preservation_message = str(home_preservation.get("message") or "")

        # A privileged process must apply the exact update that this page
        # presents.  Empty fields deliberately make the action unavailable:
        # the user can check again instead of silently installing a stale
        # system/background cache.
        self.update_manifest_path = ""
        self.update_manifest_sha256 = ""

        self.update_detail.set_visible(False)
        self.update_action_button.set_sensitive(True)
        if action == "reboot":
            self.update_action_state = "reboot"
            self.update_action_button.set_label("等待重启")
            self.update_action_button.set_sensitive(False)
            self.update_status.set_label("新版本 %s 已准备完成，请保存工作并从电源菜单重启。%s" % (version or "", source_label))
            return
        if action == "blocked":
            self.update_action_state = "check"
            self.update_action_button.set_label("检查更新")
            self.update_status.set_label(error or "此安装模式不支持该大版本 OTA。")
            self.update_detail.set_label(
                "当前安装保留了其他系统，因此不会自动执行需要重建系统的完整升级。\n"
                "已签名的常规更新仍可使用。")
            self.update_detail.set_visible(True)
            return
        if available and ready and action == "apply":
            if not manifest_path or not re.fullmatch(r"[0-9A-Fa-f]{64}", manifest_sha256):
                self.update_action_state = "check"
                self.update_action_button.set_label("检查更新")
                self.update_status.set_label("更新清单已失效，请重新检查更新。")
                return
            self.update_manifest_path = manifest_path
            self.update_manifest_sha256 = manifest_sha256.lower()
            if update_type == "major":
                self.update_detail.set_label(
                    "更新说明：\n%s\n\n升级准备：系统会自动选择安全的更新方式，并在启动检查通过后完成切换。\n%s" % (
                        notes or "暂无更新说明。",
                        preservation_message or "正在检查用户文件保留条件。",
                    ))
                self.update_detail.set_visible(True)
                if not preservation_ready:
                    self.update_manifest_path = ""
                    self.update_manifest_sha256 = ""
                    self.update_action_state = "check"
                    if home_preservation.get("strategy") == "ab_unverified":
                        self.update_action_button.set_label("重新检查")
                        self.update_status.set_label("发现新版本，但暂时无法验证 A/B 槽位。" + source_label)
                    else:
                        self.update_action_button.set_label("连接备份盘后重新检查")
                        self.update_status.set_label("发现新版本，但还不能安全开始 major OTA。" + source_label)
                    return
            self.update_action_state = "apply"
            self.update_pending_type = update_type
            self.update_action_button.set_label("立即更新")
            self.update_status.set_label("发现新版本：Ming OS %s%s" % (version or "未知", source_label))
            if update_type != "major":
                self.update_detail.set_label("更新说明：\n%s" % (notes or "暂无更新说明。"))
                self.update_detail.set_visible(True)
            return

        self.update_action_state = "check"
        self.update_action_button.set_label("检查更新")
        if available and not ready:
            self.update_status.set_label("发现版本 %s，但更新包仍在准备中，请稍后再检查。" % (version or ""))
            self.update_detail.set_label("更新说明：\n%s" % (notes or "暂无更新说明。"))
            self.update_detail.set_visible(True)
        elif error:
            self.update_status.set_label("无法读取更新状态：%s" % error)
        else:
            self.update_status.set_label("当前已是最新版本。" + source_label)

    def on_update_action(self, _btn):
        if getattr(self, "update_action_state", "check") == "apply":
            self.on_update_apply()
        else:
            self.on_update_check()

    def on_update_check(self):
        self.update_action_button.set_sensitive(False)
        self.update_bar.set_visible(True)
        self.update_bar.set_fraction(0.15)
        self.update_bar.set_text("正在检查…")
        self.update_status.set_label("正在检查更新…")
        self.update_last_error = ""
        self.update_last_output = ""

        def line(message):
            if message:
                self.update_last_output = message.strip()
                self.update_status.set_label(message)
                lower = message.lower()
                if "[ERROR]" in message:
                    self.update_last_error = message.replace("[ERROR]", "").strip()
                elif any(token in lower for token in ("authorization", "not authorized", "error", "错误")):
                    self.update_last_error = message.strip()

        def done(rc):
            self.update_bar.set_visible(False)
            self.update_action_button.set_sensitive(True)
            if rc != 0:
                detail = self.update_last_error or self.update_last_output or "请确认网络、签名和更新源后重试。"
                self.update_status.set_label("检查更新失败：%s" % detail)
                return
            self.update_status.set_label("检查完成，正在读取结果…")
            self.refresh_update_status()

        command = (["/usr/local/bin/ming-updates", "--check"]
                   if os.access("/usr/local/bin/ming-updates", os.X_OK) else ["ming-update", "check"])
        run_async(command, on_line=line, on_done=done)

    def on_hybrid_option(self, *_):
        ready = (getattr(self, "update_action_state", "") == "apply"
                 and getattr(self, "update_pending_type", "") == "major"
                 and self.update_hybrid_cancel is None)
        active = ready and self.update_hybrid_switch.get_active()
        self.update_hybrid_limit.set_sensitive(active)
        if ready:
            if active:
                already = self.update_hybrid_prepared_sha == self.update_manifest_sha256
                self.update_action_button.set_label("安装已下载更新" if already else "智能选择下载线路")
            else:
                self.update_action_button.set_label("立即更新")

    def cancel_hybrid_download(self, _button):
        callback = self.update_hybrid_cancel
        if callback is not None:
            self.update_hybrid_cancel_button.set_sensitive(False)
            self.update_status.set_label("正在停止下载与上传…")
            callback()

    def on_hybrid_download(self):
        digest = self.update_manifest_sha256
        cap = (64, 128, 256, 512)[min(3, self.update_hybrid_limit.get_selected())]
        self.update_hybrid_prepared_sha = ""
        self.update_action_button.set_sensitive(False)
        self.update_hybrid_switch.set_sensitive(False)
        self.update_hybrid_limit.set_sensitive(False)
        self.update_hybrid_cancel_button.set_sensitive(True)
        self.update_hybrid_cancel_button.set_visible(True)
        self.update_bar.set_visible(True)
        self.update_bar.pulse()
        self.update_bar.set_text("正在下载并校验…")
        self.update_status.set_label("正在比较下载线路，完成后由你确认安装。")

        def line(message):
            if not message:
                return
            sample = re.fullmatch(
                r"智能下载 · (R2|种子|继续) · 已校验 ([0-9]{1,3})% · ([0-9]+[.][0-9]{2}) MiB/s", message)
            if sample and int(sample[2]) <= 100:
                route = {"R2": "官网", "种子": "种子", "继续": "断点续传"}[sample[1]]
                self.update_bar.set_fraction(int(sample[2]) / 100)
                self.update_bar.set_text("已校验分片 %s%%" % sample[2])
                self.update_status.set_label(
                    "正在核对完整镜像…" if sample[2] == "100" else
                    "正在复用上次已校验的分片。" if sample[1] == "继续" else
                    "%s下载 · %s MiB/s" % (route, sample[3]))
            else:
                self.update_status.set_label(message)

        def done(rc):
            self.update_hybrid_cancel = None
            self.update_hybrid_cancel_button.set_visible(False)
            self.update_hybrid_switch.set_sensitive(True)
            self.update_action_button.set_sensitive(True)
            self.update_hybrid_limit.set_sensitive(True)
            if rc == 0 and self.update_manifest_sha256 == digest:
                self.update_hybrid_prepared_sha = digest
                self.update_bar.set_fraction(1.0)
                self.update_bar.set_text("镜像校验完成")
                self.update_status.set_label("已下载并校验。请点击安装已下载更新并授权；不会自动安装。")
            else:
                self.update_hybrid_prepared_sha = ""
                self.update_bar.set_visible(False)
                self.update_status.set_label("已取消下载，保留可续传进度。" if rc in (130, 143)
                                             else "下载已暂停。请检查网络和可用空间，再继续下载。" if rc == 75
                                             else "下载未完成，请重试。不会开始安装。")
            self.on_hybrid_option()

        self.update_hybrid_cancel = run_hybrid_async(
            ["ming-update", "download", "--p2p-upload-kib", str(cap), "--sha256", digest],
            on_line=line, on_done=done)

    def on_update_apply(self):
        if not self.update_manifest_path or not self.update_manifest_sha256:
            self.update_action_state = "check"
            self.update_action_button.set_label("检查更新")
            self.update_status.set_label("更新清单已过期，请先重新检查更新。")
            return
        hybrid = (getattr(self, "update_pending_type", "") == "major"
                  and self.update_hybrid_switch.get_active())
        if hybrid and self.update_hybrid_prepared_sha != self.update_manifest_sha256:
            self.on_hybrid_download()
            return
        self.update_action_button.set_sensitive(False)
        self.update_bar.set_visible(True)
        self.update_bar.set_fraction(0.1)
        self.update_bar.set_text("正在更新…")
        self.update_status.set_label("正在验证并准备更新，不会自动重启。")
        self.update_last_error = ""
        self.update_last_output = ""

        def line(message):
            if message:
                self.update_last_output = message.strip()
                self.update_status.set_label(message)
                lower = message.lower()
                if "[ERROR]" in message:
                    self.update_last_error = message.replace("[ERROR]", "").strip()
                elif any(token in lower for token in ("authorization", "not authorized", "error", "错误")):
                    self.update_last_error = message.strip()

        def done(rc):
            self.update_bar.set_fraction(1.0)
            if rc == 0:
                self.update_bar.set_text("完成")
                reboot = (getattr(self, "update_pending_type", "") == "major"
                          or os.path.exists("/run/reboot-required"))
                self.update_action_state = "reboot" if reboot else "check"
                self.update_action_button.set_sensitive(not reboot)
                self.update_action_button.set_label("等待重启" if reboot else "检查更新")
                self.update_status.set_label("已准备好更新。请先保存工作，然后从电源菜单重启。"
                                             if reboot else "更新已完成。")
                if os.access("/usr/local/bin/ming-updates", os.X_OK):
                    run_async(["/usr/local/bin/ming-updates", "--conclude"])
            else:
                self.update_bar.set_text("失败")
                detail = self.update_last_error or self.update_last_output or "更新程序没有返回可用的失败原因。"
                self.update_status.set_label("更新未完成：%s" % detail)
                self.update_action_button.set_sensitive(True)

        command = [
            "pkexec", "ming-update", "apply",
            "--manifest", self.update_manifest_path,
            "--sha256", self.update_manifest_sha256,
        ]
        if hybrid:
            command.append("--reuse-user-download")
        run_async(command, on_line=line, on_done=done)

    # ---- 5. 显示与无障碍（真实 xrandr 模式 + 独立界面大小） ----
    def build_display(self):
        sc, box = self.page_scroller()
        screen_grp = Adw.PreferencesGroup(
            title="屏幕",
            description="分辨率与刷新率来自当前显示器；应用后请在 15 秒内确认，否则自动恢复。")
        box.append(screen_grp)
        self.display_summary_row = Adw.ActionRow(
            title="正在读取显示器", subtitle="请稍候…")
        screen_grp.add(self.display_summary_row)
        self.display_output_row = Adw.ComboRow(title="显示器", subtitle="选择要调整的屏幕")
        self.display_output_row.set_model(Gtk.StringList.new(["正在读取…"]))
        self.display_mode_row = Adw.ComboRow(title="屏幕分辨率", subtitle="例如 1920 × 1080 · 60 Hz")
        self.display_mode_row.set_model(Gtk.StringList.new(["正在读取…"]))
        self.display_rotation_row = Adw.ComboRow(title="屏幕方向", subtitle="保持正常方向即可")
        self.display_rotation_row.set_model(Gtk.StringList.new(["正常", "向左旋转", "倒置", "向右旋转"]))
        self.display_output_row.connect("notify::selected", self.on_display_output_changed)
        screen_grp.add(self.display_output_row)
        screen_grp.add(self.display_mode_row)
        screen_grp.add(self.display_rotation_row)
        self.display_apply_button = Gtk.Button(label="应用显示设置")
        self.display_apply_button.add_css_class("suggested-action")
        self.display_apply_button.set_sensitive(False)
        self.display_apply_button.connect("clicked", self.on_display_apply)
        screen_grp.add(self.button_row(
            "确认保护", "变更后会出现倒计时确认；没有确认将自动恢复原设置。",
            self.display_apply_button))

        scale_grp = Adw.PreferencesGroup(
            title="界面大小",
            description="调整支持系统文字缩放的应用，不改变屏幕分辨率。")
        box.append(scale_grp)
        self.scale_options = [
            (100, "100% 标准"), (125, "125% 较大"), (150, "150% 很大"),
            (175, "175% 超大"), (200, "200% 特大"),
        ]
        self.scale_choice_row = Adw.ComboRow(title="界面大小", subtitle="此选择会保留，不会被桌面修复覆盖。")
        self.scale_choice_row.set_model(Gtk.StringList.new([label for _percent, label in self.scale_options]))
        current_percent = load_scale_preference() or 100
        if os.path.isfile("/usr/bin/ming-shell"):
            current_percent = self.read_text_scale() or current_percent
        self.scale_choice_row.set_selected(next(
            index for index, (percent, _label) in enumerate(self.scale_options)
            if percent == current_percent))
        self.scale_choice_row.connect("notify::selected", self.on_interface_scale_changed)
        scale_grp.add(self.scale_choice_row)
        if self.native_shell:
            graphics = Adw.PreferencesGroup(title="图形兼容性",
                description="如果窗口闪烁、透明或黑屏，可试用软件绘制。重新登录后生效。")
            source = os.environ.get("MING_UI_RENDER_MODE", "")
            current = {"boot": "本次使用兼容图形启动", "user": "已按个人设置启用软件绘制",
                       "no-render-node": "未找到可用的渲染设备，已使用软件绘制",
                       "automatic": "由图形工具包自动选择", "environment": "当前由会话环境指定"}.get(
                           source, "软件绘制" if os.environ.get("GSK_RENDERER") == "cairo" else "由图形工具包自动选择")
            graphics.add(Adw.ActionRow(title="当前界面绘制方式", subtitle=current))
            graphics.add(self.backend_switch_row(
                "优先使用软件绘制", "仅影响本账户的 GTK 4 界面。关闭后恢复自动选择，视频解码独立设置。",
                "appearance.software_ui", False))
            details = Gtk.Button(label="查看诊断", valign=Gtk.Align.CENTER)
            details.connect("clicked", lambda _: self.navigate_to_page("硬件与诊断"))
            graphics.add(self.button_row("显卡与视频", "查看已识别的驱动和视频解码能力。", details))
            box.append(graphics)
        self.display_page = sc
        self.display_output_items = []
        self.display_mode_items = []
        self.refresh_display_status()
        return sc

    def refresh_display_status(self):
        self.display_apply_button.set_sensitive(False)

        def done(snapshot, error):
            if self.display_page.get_root() is not self:
                return False
            snapshot = snapshot or {"ok": False, "error": error or "未知错误", "outputs": []}
            outputs = [item for item in snapshot.get("outputs", []) if item.get("connected")]
            if not snapshot.get("ok") or not outputs:
                self.display_output_items = []
                self.display_mode_items = []
                self.display_summary_row.set_title("无法读取显示器")
                self.display_summary_row.set_subtitle(snapshot.get("error") or "未检测到已连接显示器。")
                self.display_apply_button.set_sensitive(False)
                return False
            self.display_output_items = outputs
            labels = [item.get("name") or "未知显示器" for item in outputs]
            self.display_output_row.set_model(Gtk.StringList.new(labels))
            self.display_output_row.set_selected(0)
            self.display_summary_row.set_title("已检测到 %d 个显示器" % len(outputs))
            self.display_summary_row.set_subtitle("选择分辨率后应用；如画面不合适会自动恢复。")
            self.populate_display_modes()
            return False

        run_task_async(display_status_snapshot, done)

    def on_display_output_changed(self, _row, _param):
        if getattr(self, "display_output_items", None):
            self.populate_display_modes()

    def populate_display_modes(self):
        index = min(self.display_output_row.get_selected(), len(self.display_output_items) - 1)
        output = self.display_output_items[index]
        self.display_mode_items = [
            {"mode": mode["mode"], "rate": rate}
            for mode in output.get("modes", [])
            for rate in mode.get("rates", [])
        ]
        labels = ["%s%s" % (
            display_mode_label(item["mode"], item["rate"]),
            "（当前）" if item["mode"] == output.get("mode") and item["rate"] == output.get("rate") else "")
            for item in self.display_mode_items]
        self.display_mode_row.set_model(Gtk.StringList.new(labels or ["未提供可用模式"]))
        selected = next((
            position for position, item in enumerate(self.display_mode_items)
            if item["mode"] == output.get("mode") and item["rate"] == output.get("rate")), 0)
        self.display_mode_row.set_selected(selected)
        rotations = ["normal", "left", "inverted", "right"]
        self.display_rotation_row.set_selected(rotations.index(output.get("rotation"))
                                               if output.get("rotation") in rotations else 0)
        self.display_apply_button.set_sensitive(bool(self.display_mode_items))

    def on_display_apply(self, _button):
        if not self.display_output_items or not self.display_mode_items:
            return
        output = self.display_output_items[min(self.display_output_row.get_selected(), len(self.display_output_items) - 1)]
        choice = self.display_mode_items[min(self.display_mode_row.get_selected(), len(self.display_mode_items) - 1)]
        rotations = ["normal", "left", "inverted", "right"]
        rotation = rotations[min(self.display_rotation_row.get_selected(), len(rotations) - 1)]
        self.display_apply_button.set_sensitive(False)
        command = [
            DISPLAY_CONTROL_HELPER, "apply", "--output", output["name"],
            "--mode", choice["mode"], "--rate", choice["rate"], "--rotation", rotation,
        ]

        def done(rc, text, error):
            self.display_apply_button.set_sensitive(True)
            try:
                result = json.loads(text)
            except (TypeError, ValueError):
                result = {"ok": False, "error": error or text or "显示设置服务返回了无效结果。"}
            if not result.get("ok"):
                self.toast(result.get("error") or "应用显示设置失败，已保留原设置。", "error")
                return False
            self.show_display_confirmation(result["token"], result.get("expires_in", 15))
            return False

        run_capture_async(command, timeout=10, on_done=done)

    def show_display_confirmation(self, token, seconds):
        dialog = Adw.MessageDialog(
            transient_for=self,
            heading="保留此显示设置？",
            body="请确认画面清晰可用；未确认时系统会自动恢复原设置。")
        dialog.add_response("rollback", "恢复")
        dialog.add_response("confirm", "保留")
        dialog.set_default_response("confirm")
        dialog.set_response_appearance("confirm", Adw.ResponseAppearance.SUGGESTED)
        remaining = {"seconds": int(seconds)}
        state = {"finished": False, "timer": None}

        def dispatch(action, automatic=False):
            if state["finished"]:
                return False
            state["finished"] = True
            if not automatic and state["timer"] is not None:
                GLib.source_remove(state["timer"])

            def done(rc, text, error):
                try:
                    result = json.loads(text)
                except (TypeError, ValueError):
                    result = {"ok": False, "error": error or text or "显示设置操作失败。"}
                self.toast(result.get("message") if result.get("ok") else result.get("error"),
                           "info" if result.get("ok") else "error")
                self.refresh_display_status()
                return False

            run_capture_async([DISPLAY_CONTROL_HELPER, action, token], timeout=10, on_done=done)
            return False

        def tick():
            remaining["seconds"] -= 1
            if remaining["seconds"] <= 0:
                self.toast("未确认显示设置，系统正在自动恢复原设置。", "warning")
                dispatch("rollback", automatic=True)
                dialog.close()
                return False
            dialog.set_body("请在 %d 秒内确认；否则自动恢复原设置。" % remaining["seconds"])
            return True

        state["timer"] = GLib.timeout_add_seconds(1, tick)

        def respond(_dialog, response):
            action = "confirm" if response == "confirm" else "rollback"
            dispatch(action)

        dialog.connect("response", respond)
        dialog.present()

    @staticmethod
    def read_text_scale():
        rc, raw, _ = run(["gsettings", "get", "org.gnome.desktop.interface",
                          "text-scaling-factor"], timeout=3)
        try:
            value = float(raw) * 100
            return None if rc else min((100, 125, 150, 175, 200),
                                       key=lambda option: abs(option - value))
        except ValueError:
            return None

    def on_interface_scale_changed(self, row, _param):
        if getattr(self, "_restoring_scale", False):
            return
        selected = min(row.get_selected(), len(self.scale_options) - 1)
        self.apply_interface_scale(self.scale_options[selected][0])

    def on_scale_changed(self, slider):
        # Compatibility for older callers that still pass a Gtk.Scale.
        self.apply_interface_scale(int(round(slider.get_value() * 100 / 11.0)))

    def apply_interface_scale(self, percent):
        percent = min((100, 125, 150, 175, 200), key=lambda value: abs(value - int(percent)))
        if os.path.isfile("/usr/bin/ming-shell"):
            before = self.read_text_scale()
            rc, _, _ = run(["gsettings", "set", "org.gnome.desktop.interface",
                            "text-scaling-factor", "%.2f" % (percent / 100)], timeout=3)
            actual = self.read_text_scale()
            if rc or actual != percent:
                fallback = actual or before or load_scale_preference() or 100
                self._restoring_scale = True
                try:
                    self.scale_choice_row.set_selected(
                        next(i for i, (v, _) in enumerate(self.scale_options) if v == fallback))
                finally:
                    self._restoring_scale = False
                self.toast("未能确认文字大小，请检查桌面设置服务。", "error")
                return
            try:
                save_scale_preference(percent)
            except OSError:
                self.toast("文字大小已更新，无法保存本地偏好。", "warning")
            return
        size = int(round(11 * percent / 100.0))
        # 1) 系统字体
        run(["xfconf-query", "-c", "xsettings", "-p", "/Gtk/FontName", "-s", "Noto Sans CJK SC %d" % size])
        run(["xfconf-query", "-c", "xfwm4", "-p", "/general/title_font", "-s", "Noto Sans CJK SC Medium %d" % size])
        # 2) 桌面图标随字体等比（xfdesktop icon-size），基准 11→48px
        icon_px = int(round(48 * size / 11.0))
        run(["xfconf-query", "-c", "xfce4-desktop", "-p", "/desktop-icons/icon-size",
             "-n", "-t", "int", "-s", str(icon_px)])
        # 3) Dock (Plank) 图标大小：写入 settings 并重启 plank
        plank = os.path.join(HOME, ".config/plank/dock1/settings")
        dock_px = max(32, min(96, int(round(48 * size / 11.0))))
        if os.path.exists(plank):
            try:
                run(["sed", "-i", "s/^IconSize=.*/IconSize=%d/" % dock_px, plank])
                run(["bash", "-c", "pkill plank 2>/dev/null || true; sleep 1; /usr/local/bin/ming-plank-watchdog"])
            except Exception:
                pass
        # 4) GSettings 文本缩放（GTK4 应用自身也放大）
        factor = size / 11.0
        run(["gsettings", "set", "org.gnome.desktop.interface", "text-scaling-factor",
             "%.2f" % factor])
        try:
            save_scale_preference(percent)
        except OSError as exc:
            self.toast("界面大小已应用，但无法保存偏好：%s" % exc, "warning")

    def refresh_input_method_status(self):
        row = getattr(self, "input_method_status_row", None)
        if row is None:
            return
        probe_state = getattr(self, "input_method_probe_state", None)
        generation = probe_state.begin() if probe_state is not None else None

        def done(rc, output, error):
            if probe_state is not None and not probe_state.accept(generation):
                return False
            page = getattr(self, "advanced_page", None)
            if page is not None and page.get_root() is not self:
                return False
            try:
                status = json.loads(output) if rc == 0 else {}
            except (TypeError, ValueError):
                status = {}
            if (rc != 0 or not isinstance(status, dict)
                    or not isinstance(status.get("framework"), dict)
                    or not status["framework"].get("available")):
                row.set_title("输入法未就绪")
                row.set_subtitle(error or "Fcitx5 未运行，请点击修复输入法。")
                return
            engine = status.get("current_engine") or status.get("profile", {}).get("default")
            label = {"pinyin": "全拼", "wbx": "五笔", "rime": "中州韵", "keyboard-us": "英文"}.get(engine, engine or "未知")
            rime = status.get("rime", {}).get("available")
            suffix = "，中州韵已就绪" if rime else "，中州韵组件未就绪"
            row.set_title("当前输入法：%s" % label)
            row.set_subtitle("默认使用 Ctrl+Space；也可在此页直接切换%s。" % suffix)

        run_capture_async([INPUT_CONTROL_PATH, "status", "--json"], timeout=8, on_done=done)

    def set_input_method_engine(self, button, engine):
        button.set_sensitive(False)
        label = {"pinyin": "全拼", "wbx": "五笔", "rime": "中州韵", "keyboard-us": "英文"}.get(engine, engine)

        def done(rc, output, error):
            button.set_sensitive(True)
            if rc == 0:
                row = self.input_method_status_row
                row.set_subtitle("正在确认%s是否生效…" % label)
            else:
                detail = (error or output or "Fcitx5 未能切换输入法").strip()
                self.toast("切换到%s失败：%s" % (label, detail[:180]), "error")
            self.refresh_input_method_status()

        run_capture_async([INPUT_CONTROL_PATH, "set-engine", engine], timeout=10, on_done=done)

    def open_input_method_settings(self, _button):
        if self.native_shell and os.access("/usr/local/bin/ming-ime", os.X_OK):
            self.launch_first_available([["/usr/local/bin/ming-ime"]], "无法启动铭言输入法设置。")
            return
        candidates = (
            "/usr/share/applications/fcitx5-configtool.desktop",
            "/usr/share/applications/fcitx5-config-qt.desktop",
        )
        desktop_file = next((path for path in candidates if os.path.isfile(path)), "")
        if desktop_file and os.path.isfile("/usr/local/bin/ming-launch"):
            run_capture_async(
                ["/usr/local/bin/ming-launch", "--desktop-file", desktop_file, "--source", "settings"],
                timeout=8,
                on_done=lambda rc, output, error: self.toast(
                    "无法打开输入法设置：%s" % (error or output or "启动代理失败"),
                    "error") if rc else None)
            return
        self.launch_first_available([["fcitx5-config-qt"], ["fcitx5-configtool"]],
                                    "无法打开输入法设置，请检查是否已安装 Fcitx5 图形配置工具。")

    # ---- 5.5 关怀模式：契约 §5.10 的 care.* 键 ----
    def build_care(self):
        """关怀模式页。每个控件直接读写 settings.json 的 `care.*` 键。

        契约 §5.10 允许的档位都是**窄区间**（如 icon_scale 1.0–1.6），
        所以滑条上下界直接钉成契约值，用户拖不出范围外的数值。
        """
        sc, box = self.page_scroller()
        self.care_page = sc

        master_grp = Adw.PreferencesGroup(
            title="关怀模式",
            description="支持关怀模式的界面可以放大图标、文字和点击区域，减少动效。")
        box.append(master_grp)
        self.care_master_row = self.backend_switch_row(
            "开启关怀模式",
            "一次性放大界面并提高对比度；下面各项可以再单独微调。",
            "care.enabled", False)
        master_grp.add(self.care_master_row)

        size_grp = Adw.PreferencesGroup(
            title="界面大小",
            description="标准大小为 1.00 倍。开启关怀模式后，支持的应用采用以下倍率。")
        box.append(size_grp)
        size_grp.add(self.backend_float_scale_row(
            "图标大小", "1.00–1.60 倍。部分任务栏图标会根据屏幕宽度自动调整。",
            "care.icon_scale", 1.0, 1.6, 0.05, 1.25, 2))
        size_grp.add(self.backend_float_scale_row(
            "文字大小", "1.00–2.00 倍。正文、标签与菜单一起放大。",
            "care.text_scale", 1.0, 2.0, 0.05, 1.25, 2))
        size_grp.add(self.backend_float_scale_row(
            "光标大小", "1.00–2.00 倍。鼠标指针跟随放大，便于定位。",
            "care.cursor_scale", 1.0, 2.0, 0.05, 1.5, 2))

        visual_grp = Adw.PreferencesGroup(
            title="对比度与动效",
            description="对比度越高，文字与背景的差别越明显；动效越弱，界面越安静。")
        box.append(visual_grp)
        visual_grp.add(self.backend_combo_row(
            "对比度", "标准 / 高 / 最高。看不清小字时选「最高」。",
            "care.contrast", ["标准", "高", "最高"],
            ["normal", "high", "maximum"], 1))
        visual_grp.add(self.backend_combo_row(
            "动效", "标准 / 减弱 / 关闭。对闪烁或移动敏感时请选「关闭」。",
            "care.motion", ["标准", "减弱", "关闭"],
            ["normal", "reduced", "none"], 1))

        input_grp = Adw.PreferencesGroup(
            title="操作辅助",
            description="让键盘导航更清楚，并减少手抖造成的误触。")
        box.append(input_grp)
        input_grp.add(self.backend_switch_row(
            "扩大可点击区域", "在支持的控件上增大点击范围。",
            "care.larger_hit_targets", True))
        if not self.native_shell:
            input_grp.add(self.backend_switch_row(
                "粗焦点框", "用键盘切换焦点时显示明显的粗边框。",
                "care.focus_ring", True))
            input_grp.add(self.backend_scale_row(
                "点击防误触延迟", "按下后延迟这么久才生效。0 为关闭（毫秒）。",
                "care.click_delay", 0, 1000, 50, 0))
            input_grp.add(self.backend_switch_row(
                "粘滞键", "组合键可以依次按下，不必同时按住。",
                "care.sticky_keys", False))

        read_grp = Adw.PreferencesGroup(
            title="读屏",
            description="需要屏幕阅读器 orca。未安装时本项不可用，也不会假装成功。")
        box.append(read_grp)
        orca_available = bool(shutil.which("orca"))
        if orca_available:
            read_grp.add(self.backend_switch_row("读屏朗读", "在下次登录时启动 Orca。",
                                                 "care.read_aloud", False))
        else:
            hint_row = Adw.ActionRow(title="未检测到 Orca", subtitle="安装屏幕阅读器后重新打开设置。")
            hint_row.set_sensitive(False)
            read_grp.add(hint_row)

        apply_grp = Adw.PreferencesGroup(title="刷新外观")
        box.append(apply_grp)
        regen_button = Gtk.Button(label="重新生成")
        regen_button.connect("clicked", lambda _b: self.regenerate_tokens())
        apply_grp.add(self.button_row(
            "刷新桌面样式", "如果改动没有显示，可重新生成桌面样式。部分应用需要重新打开。",
            regen_button))

        return sc

    @staticmethod
    def _token_generator_candidates():
        """`ming-tokens-gen` 的候选路径，按优先级排列。

        安装态在 `TOKENS_GENERATOR`；开发树里它在 `desktop/lib/` 下
        （`assets/` 与 `desktop/` 平级）—— 这两者布局不同，写死一个必然漏另一个。
        """
        here = os.path.dirname(os.path.realpath(__file__))     # …/assets
        repo = os.path.dirname(here)                            # 仓库根
        return [
            "/usr/bin/ming-tokens-gen",
            TOKENS_GENERATOR,
            os.path.join(repo, "desktop", "lib", "ming-tokens-gen"),
            os.path.join(repo, "lib", "ming-tokens-gen"),
        ]

    def regenerate_tokens(self):
        """运行 `ming-tokens-gen` 重建界面令牌（契约 §5.1）。

        设置写进 settings.json 只是"存下来了"；顶栏 / Dock / 已打开的窗口
        要真正变样，必须重新生成 tokens.css。这里用子进程，不阻塞界面。
        """
        generator = None
        for candidate in self._token_generator_candidates():
            if os.access(candidate, os.X_OK):
                generator = candidate
                break
        if not generator:
            self.toast("找不到 ming-tokens-gen，界面令牌未重建。", "error")
            return

        def done(rc, output, error):
            if rc == 0:
                self.toast("桌面样式已重新生成。部分应用需要重新打开。", "info")
            else:
                self.toast("重建界面令牌失败：%s" % (error or output or rc), "error")

        cmd = [generator]
        if self.native_shell:
            cmd.extend(["--settings", str(native_config("settings.json"))])
        run_capture_async(cmd, timeout=30, on_done=done)

    # ---- 6. 高级设置：只展示 Ming 桌面仍然支持的有效选项 ----
    def build_advanced(self):
        sc, box = self.page_scroller()
        self.advanced_page = sc

        intro = Adw.PreferencesGroup(
            title="Ming 高级设置",
            description="这些选项直接控制 Ming 桌面当前使用的后端，并在写入后检查是否真正生效。")
        box.append(intro)
        intro.add(Adw.ActionRow(
            title="兼容模式说明",
            subtitle="桌面图标、工作区和悬浮任务栏由 Ming 桌面统一管理。"))

        input_grp = Adw.PreferencesGroup(
            title="输入法",
            description="用铭言切换英文、全拼、五笔和中州韵，管理候选窗和离线词库。")
        box.append(input_grp)
        self.input_method_status_row = Adw.ActionRow(
            title="正在读取输入法状态", subtitle="正在检查 Fcitx5 和 Rime...")
        input_grp.add(self.input_method_status_row)
        pinyin_button = Gtk.Button(label="拼音")
        rime_button = Gtk.Button(label="中州韵（Rime）")
        config_button = Gtk.Button(label="铭言输入法" if self.native_shell else "输入法设置")
        pinyin_button.connect("clicked", self.set_input_method_engine, "pinyin")
        rime_button.connect("clicked", self.set_input_method_engine, "rime")
        config_button.connect("clicked", self.open_input_method_settings)
        input_grp.add(self.button_row("切换输入法", "拼音适合普通中文输入，Rime 适合自定义词库。", pinyin_button))
        input_grp.add(self.button_row("切换输入法", "需要扩展词库时选择中州韵；组件未就绪会明确提示。", rime_button))
        input_grp.add(self.button_row("高级输入法设置", "在铭言中管理输入方案、候选窗和个人词库。", config_button))
        self.refresh_input_method_status()

        if not self.native_shell:
            window_grp = Adw.PreferencesGroup(title="窗口行为")
            box.append(window_grp)
            window_grp.add(self.backend_combo_row(
                "窗口聚焦方式", "单击更适合触屏；跟随鼠标适合传统桌面。",
                "focus_mode", ["单击聚焦", "跟随鼠标"], ["click", "follows"]))
            window_grp.add(self.backend_scale_row(
                "窗口自动置顶延迟", "仅在跟随鼠标模式下生效，单位毫秒。",
                "window_raise_delay", 0, 2000, 100, 250))
            window_grp.add(self.backend_switch_row(
                "减少动态效果", "关闭抽屉、应用启动和小组件的动态过渡。",
                "reduced_motion", False))
            window_grp.add(self.backend_combo_row(
                "合成器模式", "自动模式优先；老显卡或虚拟机可选择软件模式。",
                "compositor_profile", ["自动", "软件兼容", "关闭"],
                ["auto", "software", "off"]))

        else:
            intro.add(self.backend_switch_row(
                "桌面轻量模式", "适合老电脑。多任务切换只显示图标和标题，减少桌面动效。"
                "关闭后恢复原有偏好，不影响铭卫的应用内轻量模式。",
                "appearance.lightweight", False))
            intro.add(self.backend_switch_row(
                "界面动效", "控制支持 Ming 桌面样式的应用过渡效果。", "appearance.animations", True))
            intro.add(Adw.ActionRow(title="全屏时唤出任务栏",
                subtitle="按 Super + H 临时显示任务栏。是否允许鼠标从底边唤出，可在控制中心调整。"))
            tools = Adw.PreferencesGroup(title="软件来源与兼容性")
            box.append(tools)
            self.add_tool(tools, "软件源镜像", "查看并选择 Debian 软件包下载源。", "ming-mirrors")
            self.add_tool(tools, "Windows 应用兼容助手", "选择 EXE 或 MSI，查找原生替代或查看兼容环境。", "ming-compat")

        power_grp = Adw.PreferencesGroup(title="电源策略")
        box.append(power_grp)
        power_grp.add(self.backend_combo_row(
            "合上笔记本盖子", "交流电与电池使用同一策略，写入后立即读回确认。",
            "lid_close_action", ["不执行操作", "挂起", "休眠"],
            ["nothing", "suspend", "hibernate"], default_index=1))

        audio_grp = Adw.PreferencesGroup(
            title="声音设备",
            description="选择声音从主板模拟输出、HDMI、蓝牙或 USB 输出；手动选择不会被自动修复覆盖。")
        box.append(audio_grp)
        self.audio_output_combo = self.audio_output_row()
        audio_grp.add(self.audio_output_combo)
        self.audio_playback_status_row = Adw.ActionRow(
            title="声音播放状态", subtitle="正在读取当前音频输出...")
        refresh_playback = Gtk.Button(label="刷新")
        refresh_playback.set_valign(Gtk.Align.CENTER)
        refresh_playback.connect("clicked", lambda _button: self.refresh_audio_output_devices())
        self.audio_playback_status_row.add_suffix(refresh_playback)
        audio_grp.add(self.audio_playback_status_row)
        self.audio_playback_repair_button = Gtk.Button(label="修复声音播放")
        self.audio_playback_repair_button.add_css_class("suggested-action")
        self.audio_playback_repair_button.connect("clicked", self.on_audio_repair_playback)
        audio_grp.add(self.button_row(
            "修复声音播放",
            "仅在默认输出缺失、静音或配置无效时恢复播放；有效的 HDMI、蓝牙和 USB 选择不会被改写。",
            self.audio_playback_repair_button))
        audio_grp.add(self.backend_collection_row(
            "音频输入", "选择内置麦克风或外接录音设备。",
            ["audio", "list", "input"], ["audio", "set", "input"]))

        call_audio_grp = Adw.PreferencesGroup(
            title="声音与通话", description="可安全检查内置麦克风；修复不会覆盖蓝牙、USB 或 HDMI 设备。")
        box.append(call_audio_grp)
        self.call_audio_status_row = Adw.ActionRow(
            title="通话音频状态", subtitle="正在读取麦克风、静音与全双工配置...")
        refresh_call_audio = Gtk.Button(label="刷新状态")
        refresh_call_audio.set_valign(Gtk.Align.CENTER)
        refresh_call_audio.connect("clicked", lambda _button: self.refresh_call_audio_status())
        self.call_audio_status_row.add_suffix(refresh_call_audio)
        call_audio_grp.add(self.call_audio_status_row)
        self.audio_repair_button = Gtk.Button(label="修复通话音频")
        self.audio_repair_button.add_css_class("suggested-action")
        self.audio_repair_button.connect("clicked", self.on_audio_repair_call)
        call_audio_grp.add(self.button_row(
            "修复通话音频", "只在内置麦克风缺失时恢复全双工配置。", self.audio_repair_button))
        self.audio_test_button = Gtk.Button(label="三秒麦克风测试")
        self.audio_test_button.connect("clicked", self.on_audio_test_input)
        call_audio_grp.add(self.button_row(
            "三秒麦克风测试", "录制 3 秒并仅报告是否检测到有效声音数据。", self.audio_test_button))
        GLib.idle_add(self.refresh_audio_output_devices)
        GLib.idle_add(self.refresh_call_audio_status)

        defaults_grp = Adw.PreferencesGroup(
            title="默认应用", description="仅显示已安装且声明支持对应用途的应用。")
        box.append(defaults_grp)
        defaults_grp.add(self.backend_collection_row(
            "网页浏览器", "用于网页链接。",
            ["default-app", "list", "browser"], ["default-app", "set", "browser"]))
        defaults_grp.add(self.backend_collection_row(
            "邮件应用", "用于电子邮件链接。",
            ["default-app", "list", "mail"], ["default-app", "set", "mail"]))
        defaults_grp.add(self.backend_collection_row(
            "文件管理器", "用于文件夹和磁盘位置。",
            ["default-app", "list", "files"], ["default-app", "set", "files"]))

        if not self.native_shell:
            dock_grp = Adw.PreferencesGroup(title="Ming 程序坞")
            box.append(dock_grp)
            dock_grp.add(self.backend_scale_row(
                "图标大小", "调整 Dock 的基础图标尺寸。",
                "dock_icon_size", 32, 96, 4, 48))

            # 契约 `:154` dock.zoom（总开关）与 `:155` dock.zoom_max（放大到多少）。
            #
            # **必须先开关后幅度**：关掉放大时下面那个滑条没有意义，置灰即可；
            # 反过来先摆幅度再摆开关会让用户以为"拖到 110 就是关掉"（实际仍放大 10%）。
            #
            # 幅度滑条的范围从旧的 100–180 收到契约的 110–180（`:155`）——
            # 原来 GUI 给 100，而后端已按契约拒 <110，用户拖到 100 会拿到
            # "范围 110–180"的错误却看不出为什么。默认值同步成契约的 140。
            #
            # 联动用 `gate` 而不是"开关变了就 set_sensitive"：两条异步回读的完成
            # 顺序不确定，谁后到谁说了算 —— 用 gate 让**滑条自己的 loaded()**
            # 做最终裁决，与"哪个先回来"无关。
            self._dock_zoom_enabled = True
            zoom_row = self.backend_scale_row(
                "放大幅度", "悬停时图标放大到多少。关闭上面的开关即完全不放大。",
                "dock_zoom_percent", 110, 180, 5, 140,
                gate=lambda: self._dock_zoom_enabled)

            def on_zoom_toggled(active):
                # 记住状态（gate 读它），并把滑条立即同步成同一状态。
                # 滑条若还没回读完成，它自己的 loaded() 会用 gate() 再裁一次。
                self._dock_zoom_enabled = bool(active)
                scale = getattr(zoom_row, "row_scale", None)
                if scale is not None:
                    scale.set_sensitive(self._dock_zoom_enabled)

            dock_grp.add(self.backend_switch_row(
                "悬停放大", "鼠标悬停在 Dock 图标上时放大。关闭后图标尺寸恒定。",
                "dock_zoom", True, on_change=on_zoom_toggled))
            dock_grp.add(zoom_row)
            dock_grp.add(self.backend_combo_row(
                "隐藏方式", "智能隐藏只在窗口挡住 Dock 时收起。",
                "dock_hide_mode", ["始终显示", "智能隐藏", "自动隐藏"],
                ["never", "intellihide", "autohide"]))

        notify_grp = Adw.PreferencesGroup(title="通知")
        box.append(notify_grp)
        notify_grp.add(self.backend_switch_row(
            "免打扰", "保留通知历史，但暂时不显示弹窗。",
            "notification_dnd", False))
        notify_grp.add(self.backend_scale_row(
            "历史记录数量", "小组件最多保留和显示的最近通知数量。",
            "notification_history_size", 10, 200, 10, 50))

        autostart_grp = Adw.PreferencesGroup(
            title="登录时自动启动",
            description="Ming 桌面必需服务会显示但不能禁用；其他项目可随时开关。")
        box.append(autostart_grp)
        self.load_autostart_group(autostart_grp)

        if self.native_shell:
            return sc

        repair_grp = Adw.PreferencesGroup(
            title="兼容性与修复",
            description="修复操作只恢复 Ming 桌面组件，不重置个人文件。")
        box.append(repair_grp)
        display_repair = Gtk.Button(label="重新应用桌面配置")
        display_repair.connect(
            "clicked",
            lambda _button: self.run_helper(["ming-helper", "repair-display"], "桌面配置修复"))
        repair_grp.add(self.button_row(
            "桌面、Dock 与壁纸", "重新应用当前分辨率、壁纸、Dock 和透明度策略。",
            display_repair))
        self.window_manager_repair_button = Gtk.Button(label="修复窗口控制")
        self.window_manager_repair_button.add_css_class("suggested-action")
        self.window_manager_repair_button.connect("clicked", self.on_window_manager_repair)
        repair_grp.add(self.button_row(
            "窗口最小化、最大化与关闭", "仅检查并恢复 Xfwm 窗口控制，不会关闭正在编辑的文档。",
            self.window_manager_repair_button))
        diagnostics = Gtk.Button(label="打开兼容性诊断")
        diagnostics.connect(
            "clicked",
            lambda _button: self.run_helper(["ming-driver-diagnose"], "兼容性诊断"))
        repair_grp.add(self.button_row(
            "兼容性诊断", "查看底层 Xfconf、显卡、输入、音频和网络状态。",
            diagnostics))
        return sc

    def on_window_manager_repair(self, _button):
        """Run the X11 repair outside GTK and leave every client application intact."""
        button = self.window_manager_repair_button
        button.set_sensitive(False)
        button.set_label("正在检查...")

        def done(rc, output, error):
            if self.advanced_page.get_root() is not self:
                return False
            button.set_sensitive(True)
            button.set_label("修复窗口控制")
            log_path = os.path.join(HOME, ".cache", "ming-os", "window-manager.log")
            if rc == 0:
                self.toast("窗口控制已检查并恢复；不会关闭任何应用。日志：%s" % log_path, "info")
            else:
                reason = compact_output(error or output, max_lines=2)
                self.toast("窗口控制未恢复：%s。日志：%s" % (
                    reason or "请稍后重试", log_path), "error")
            return False

        run_capture_async(["ming-window-control", "repair"], timeout=20, on_done=done)

    # ---- 声音输出：始终通过共享 DeviceControl 读回和切换 ----
    def audio_output_row(self):
        row = Adw.ComboRow(
            title="音频输出",
            subtitle="选择内置扬声器、HDMI、蓝牙或 USB 输出。",
            model=Gtk.StringList.new(["正在读取..."]))
        row.choice_ids = []
        row._ming_populating = False
        row.set_sensitive(False)
        row.connect("notify::selected", self.on_audio_output_selected)
        return row

    @staticmethod
    def _audio_status_from_command(rc, output, error):
        try:
            status = json.loads(output) if output else {}
        except (TypeError, ValueError):
            status = {}
        if not isinstance(status, dict):
            status = {}
        if not status:
            status = {
                "available": False, "server_available": False,
                "playback_ready": False,
                "error": error or output or "声音状态工具未返回可读数据。",
            }
        elif rc != 0 and not status.get("error"):
            status["error"] = error or output or "声音状态工具未成功完成。"
        return status

    def refresh_audio_output_devices(self):
        if not hasattr(self, "audio_output_combo"):
            return False
        generation = self.playback_audio_probe_state.begin()
        row = self.audio_output_combo
        row.set_sensitive(False)
        row.set_subtitle("正在读取当前输出、静音和播放配置...")
        self.audio_playback_repair_button.set_sensitive(False)

        def done(rc, output, error):
            if not self.playback_audio_probe_state.accept(generation):
                return False
            if self.advanced_page.get_root() is not self:
                return False
            status = self._audio_status_from_command(rc, output, error)
            self.apply_audio_output_status(status)
            return False

        run_capture_async(
            device_control_cli_command("audio-status", "--json"), timeout=10, on_done=done)
        return False

    def apply_audio_output_status(self, status):
        status = status or {}
        row = self.audio_output_combo
        all_devices = status.get("playback_devices") or []
        devices = [device for device in all_devices if isinstance(device, dict) and
                   device.get("id") and device.get("available")]
        default_sink = str(status.get("default_sink") or "")
        current = next((device for device in all_devices
                        if isinstance(device, dict) and device.get("id") == default_sink), None)
        current_label = audio_output_label(current) if current else "未选择可用输出"
        ready = bool(status.get("playback_ready"))
        error = str(status.get("error") or "")

        row._ming_populating = True
        try:
            if devices:
                row.choice_ids = [str(device["id"]) for device in devices]
                row.set_model(Gtk.StringList.new([audio_output_label(device) for device in devices]))
                selected = next(
                    (index for index, device in enumerate(devices)
                     if device.get("id") == default_sink or device.get("active")), 0)
                row.set_selected(selected)
                row.set_sensitive(True)
                row.set_subtitle("当前：%s%s" % (
                    current_label, " · 可手动切换" if ready else " · 需要修复"))
            else:
                row.choice_ids = []
                row.set_model(Gtk.StringList.new(["未检测到可用输出"])); row.set_selected(0)
                row.set_sensitive(False)
                row.set_subtitle(error or "请检查声卡、HDMI 显示器或蓝牙设备。")
        finally:
            row._ming_populating = False

        if ready:
            self.audio_playback_status_row.set_title("声音播放正常")
            self.audio_playback_status_row.set_subtitle("当前输出：%s。" % current_label)
        else:
            self.audio_playback_status_row.set_title("声音播放需要修复")
            self.audio_playback_status_row.set_subtitle(
                "当前输出：%s。%s" % (current_label, error or "请选择可用输出或执行修复。"))
        # The session helper can start PulseAudio, so an unavailable daemon is
        # recoverable and must not leave users with a disabled repair button.
        self.audio_playback_repair_button.set_sensitive(True)

    def on_audio_output_selected(self, row, _property):
        if getattr(row, "_ming_populating", False):
            return
        choice_ids = getattr(row, "choice_ids", [])
        selected = row.get_selected()
        if selected < 0 or selected >= len(choice_ids):
            return
        output_id = choice_ids[selected]
        generation = self.playback_audio_probe_state.begin()
        row.set_sensitive(False)
        row.set_subtitle("正在切换音频输出并读回确认...")

        def done(rc, output, error):
            if not self.playback_audio_probe_state.accept(generation):
                return False
            if self.advanced_page.get_root() is not self:
                return False
            try:
                result = json.loads(output) if output else {}
            except (TypeError, ValueError):
                result = {}
            if rc == 0 and isinstance(result, dict) and result.get("ok"):
                status = result.get("status") or {}
                self.apply_audio_output_status(status)
                self.remember_audio_output(output_id)
                self.toast("已切换到 %s。" % audio_output_label(next(
                    (item for item in status.get("playback_devices", [])
                     if item.get("id") == output_id), {"id": output_id})), "info")
            else:
                reason = (result.get("error") if isinstance(result, dict) else "") or error or output
                self.toast("音频输出未切换：%s" % (reason or "请刷新后重试。"), "error")
                self.refresh_audio_output_devices()
            return False

        run_capture_async(
            device_control_cli_command("audio-select-output", "--id", output_id),
            timeout=12, on_done=done)

    def remember_audio_output(self, output_id):
        """Persist only after DeviceControl has confirmed the selected sink."""
        def done(rc, output, error):
            try:
                result = json.loads(output) if output else {}
            except (TypeError, ValueError):
                result = {}
            if rc != 0 or not result.get("ok"):
                self.toast("输出已切换，但无法保存为下次默认：%s" % (
                    result.get("error") or error or "请稍后重试。"), "warning")
            return False

        run_capture_async(
            [SETTINGS_BACKEND, "audio", "remember", "output", output_id],
            timeout=8, on_done=done)

    def on_audio_repair_playback(self, _button):
        generation = self.playback_audio_probe_state.begin()
        self.audio_playback_repair_button.set_sensitive(False)
        self.audio_playback_repair_button.set_label("正在修复...")

        def done(rc, output, error):
            if not self.playback_audio_probe_state.accept(generation):
                return False
            if self.advanced_page.get_root() is not self:
                return False
            self.audio_playback_repair_button.set_label("修复声音播放")
            try:
                result = json.loads(output) if output else {}
            except (TypeError, ValueError):
                result = {}
            status = result.get("status") if isinstance(result, dict) else None
            if status:
                self.apply_audio_output_status(status)
            if rc == 0 and isinstance(result, dict) and result.get("ok"):
                message = ("已恢复声音播放。" if result.get("changed")
                           else "当前有效输出保持不变。")
                self.toast(message, "info")
            else:
                reason = audio_failure_summary(result, error or output)
                self.toast("声音播放未恢复：%s" % reason, "error")
                self.refresh_audio_output_devices()
            return False

        run_capture_async(
            audio_session_cli_command("ensure", "--json"), timeout=15, on_done=done)

    def refresh_call_audio_status(self):
        generation = self.audio_probe_state.begin()
        self.call_audio_status_row.set_title("通话音频状态")
        self.call_audio_status_row.set_subtitle("正在读取麦克风、静音与全双工配置...")
        self.audio_repair_button.set_sensitive(False)
        self.audio_test_button.set_sensitive(False)

        def done(status, error):
            if not self.audio_probe_state.accept(generation):
                return False
            if self.advanced_page.get_root() is not self:
                return False
            status = status or {"available": False, "call_ready": False,
                                "error": error or "声音状态读取失败。"}
            available = bool(status.get("available"))
            call_ready = bool(status.get("call_ready"))
            input_state = "已检测到" if status.get("physical_input_present") else "未检测到"
            muted = status.get("input_muted")
            muted_text = "未知" if muted is None else ("已静音" if muted else "未静音")
            self.call_audio_status_row.set_title(
                "通话音频正常" if call_ready else "通话音频需要注意")
            self.call_audio_status_row.set_subtitle(
                "输入：%s · 麦克风：%s · 全双工：%s%s" % (
                    input_state, muted_text,
                    "已启用" if status.get("duplex_profile_active") else "未启用",
                    (" · 原因：%s" % status.get("error")) if status.get("error") else ""))
            self.audio_repair_button.set_sensitive(available)
            self.audio_test_button.set_sensitive(available)
            return False

        run_task_async(audio_status_snapshot, done)

    def on_audio_repair_call(self, _button):
        generation = self.audio_probe_state.begin()
        self.audio_repair_button.set_sensitive(False)
        self.audio_repair_button.set_label("正在修复...")

        def done(result, error):
            if not self.audio_probe_state.accept(generation):
                return False
            if self.advanced_page.get_root() is not self:
                return False
            self.audio_repair_button.set_label("修复通话音频")
            result = result or {"ok": False, "error": error or "通话音频修复失败。"}
            if result.get("ok"):
                message = (
                    "已恢复内置通话音频。" if result.get("changed")
                    else "现有通话输入保持不变，未覆盖外接音频设备。")
                self.toast(message, "info")
            else:
                self.toast("通话音频修复未成功：%s" % (
                    result.get("error") or "未返回可读原因。"), "error")
            self.refresh_call_audio_status()
            return False

        run_task_async(audio_repair_call_snapshot, done)

    def on_audio_test_input(self, _button):
        generation = self.audio_probe_state.begin()
        self.audio_test_button.set_sensitive(False)
        self.audio_test_button.set_label("正在进行 3 秒测试...")

        def done(result, error):
            if not self.audio_probe_state.accept(generation):
                return False
            if self.advanced_page.get_root() is not self:
                return False
            self.audio_test_button.set_label("三秒麦克风测试")
            result = result or {"ok": False, "error": error or "麦克风测试失败。"}
            if result.get("ok"):
                self.toast("3 秒麦克风测试通过，已检测到有效声音数据（%s 字节）。" % (
                    result.get("bytes", 0)), "info")
            else:
                self.toast("3 秒麦克风测试未通过：%s" % (
                    result.get("error") or "未检测到有效声音数据。"), "error")
            self.refresh_call_audio_status()
            return False

        run_task_async(audio_test_input_snapshot, done)

    # ---- 7. 硬件与诊断：老电脑网络、驱动、打印、诊断包 ----
    def open_compatibility_report(self, *_):
        try:
            native_page_module("ming_compat_report27").present(self)
        except (OSError, ImportError, ValueError, RuntimeError):
            self.toast("兼容性报告暂时无法打开，仍可查看设备卡片。", "warning")

    def build_hardware(self):
        sc, box = self.page_scroller()

        summary = Adw.PreferencesGroup(
            title="硬件状态",
            description="查看本机已识别的设备、驱动和实际验证过的功能。未测试的项目可稍后检查。")
        box.append(summary)

        self.hardware_summary_row = Adw.ActionRow(
            title="正在读取硬件状态", subtitle="设备卡片来自 Ming 硬件状态服务...")
        summary.add(self.hardware_summary_row)
        self.compatibility_button = Gtk.Button(label="查看兼容报告")
        self.compatibility_button.connect("clicked", self.open_compatibility_report)
        summary.add(self.button_row("软硬件兼容性", "在本机检测，不联网、不上传、不会自动修复。",
                                    self.compatibility_button))
        self.hardware_refresh_button = Gtk.Button(label="刷新硬件信息")
        self.hardware_refresh_button.connect(
            "clicked", lambda _button: self.refresh_hardware_status())
        summary.add(self.button_row(
            "重新检测", "重新读取结构化设备卡片和 Broadcom 状态。",
            self.hardware_refresh_button))

        boot = Adw.ExpanderRow(title="启动方式与排查", subtitle="正在读取本次启动方式…")
        boot.add_row(Adw.ActionRow(title="默认启动提示 Invalid partition table",
            subtitle="如果手动选择能启动，请先核对固件启动顺序。UEFI 下查找 Ming OS，传统 BIOS 下确认安装目标硬盘。请保留其他系统的启动项，不要初始化磁盘。"))
        boot.add_row(Adw.ActionRow(title="安装完成后仍显示启动画面",
            subtitle="等待系统完成重启，按提示移除安装介质。若又回到安装界面，请从启动菜单选择内置系统，不要重复安装。"))
        summary.add(boot)
        run_task_async(boot_path_hint, lambda text, error: boot.set_subtitle(
            text or "无法确认启动方式，请在固件中检查。"))

        hardware_grp = Adw.PreferencesGroup(
            title="设备卡片",
            description="默认不显示原始日志，避免把难读的底层输出当作故障说明。")
        box.append(hardware_grp)
        self.hardware_graphics_row = Adw.ActionRow(
            title="显卡", subtitle="正在读取显卡与驱动...")
        self.hardware_audio_row = Adw.ActionRow(
            title="声卡", subtitle="正在读取声卡与驱动...")
        self.hardware_network_row = Adw.ActionRow(
            title="网络", subtitle="正在读取网络接口与驱动...")
        for row in (
                self.hardware_graphics_row, self.hardware_audio_row,
                self.hardware_network_row):
            hardware_grp.add(row)

        net_grp = Adw.PreferencesGroup(title="网络修复", description="优先使用更稳的 wpa_supplicant；如果某台机器更适合 iwd，可以一键切换。")
        box.append(net_grp)
        wpa = Gtk.Button(label="修复无线网络（推荐）")
        wpa.add_css_class("suggested-action")
        wpa.connect("clicked", lambda _b: self.run_helper(["pkexec", "/usr/local/bin/ming-network-repair", "--use-wpa"], "网络修复"))
        iwd = Gtk.Button(label="切换为 iwd 后端")
        iwd.connect("clicked", lambda _b: self.run_helper(["pkexec", "/usr/local/bin/ming-network-repair", "--use-iwd"], "网络修复"))
        scan = Gtk.Button(label="查看驱动检测")
        scan.connect("clicked", lambda _b: self.run_helper(["ming-driver-diagnose"], "驱动检测"))
        net_grp.add(self.button_row("无线网络修复", "切换到 wpa_supplicant 并重启网络服务，连接可能短暂中断。", wpa))
        net_grp.add(self.button_row("无线后端切换", "少数新机器可尝试 iwd；老机器建议保持推荐模式。", iwd))
        if self.native_shell:
            self.add_tool(net_grp, "驱动检测", "查看显卡、声卡和网卡信息。", "ming-care", "--page", "devices")
        elif shutil.which("ming-driver-diagnose"):
            net_grp.add(self.button_row("驱动检测", "查看显卡、声卡、无线网卡和缺失 firmware 线索。", scan))

        broadcom_grp = Adw.PreferencesGroup(
            title="Broadcom 无线兼容",
            description="默认使用内核开源驱动；b43 私有固件不可内置到公开 ISO，仅显示兼容说明；只在官方支持设备没有无线接口时提供离线 STA 备选。")
        if os.access("/usr/local/sbin/ming-broadcom-driver", os.X_OK):
            box.append(broadcom_grp)
        self.broadcom_row = Adw.ActionRow(title="Broadcom 无线驱动")
        self.broadcom_button = Gtk.Button()
        self.broadcom_button.set_valign(Gtk.Align.CENTER)
        self.broadcom_button.connect("clicked", self.on_broadcom_action)
        self.broadcom_row.add_suffix(self.broadcom_button)
        broadcom_grp.add(self.broadcom_row)
        self.broadcom_row.set_subtitle("正在后台检测设备与驱动状态...")
        self.broadcom_button.set_visible(False)

        print_grp = Adw.PreferencesGroup(title="打印机与扫描仪", description="支持 USB 打印、局域网 IPP/AirPrint、常见打印机驱动和基础扫描。")
        box.append(print_grp)
        printer = Gtk.Button(label="打开打印机")
        printer.connect("clicked", self.open_printer_settings)
        scanner = Gtk.Button(label="打开扫描")
        scanner.connect("clicked", lambda _b: self.launch_first_available([["simple-scan"], ["document-scanner"]], "未找到扫描程序。"))
        print_grp.add(self.button_row("添加打印机", "打开图形化打印机管理器。", printer))
        detect = Gtk.Button(label="检测 USB 打印机")
        detect.connect("clicked", lambda _b: self.launch_first_available(
            [["/usr/local/bin/ming-printer-status"]], "未找到打印机检测组件。"))
        print_grp.add(self.button_row("USB 连接与驱动状态", "在本机只读检测，区分未识别、未匹配与打印队列。", detect))
        print_grp.add(self.button_row("扫描文档", "打开扫描工具。", scanner))

        diag_grp = Adw.PreferencesGroup(title="诊断与可选增强", description="按需生成诊断包、检查磁盘健康或修复输入法。")
        box.append(diag_grp)
        bundle = Gtk.Button(label="生成诊断包")
        bundle.connect("clicked", lambda _b: self.run_helper(["ming-diagnostic-bundle"], "问题诊断"))
        upload = Gtk.Button(label="反馈问题")
        upload.add_css_class("suggested-action")
        upload.connect("clicked", self.confirm_diagnostic_upload)
        classic = Gtk.Button(label="切换经典轻量模式")
        classic.connect("clicked", lambda _b: self.run_helper(["ming-classic-mode"], "经典轻量模式"))
        disk_health = Gtk.Button(label="检查磁盘健康")
        disk_health.connect("clicked", lambda _b: self.launch_first_available(
            [["gnome-disks"]], "未找到磁盘工具。"))
        surface = Gtk.Button(label="安装 Surface 支持")
        surface.connect("clicked", self.on_surface_support)
        input_repair = Gtk.Button(label="修复输入法")
        input_repair.connect(
            "clicked",
            lambda _b: self.run_helper(
                ["/usr/local/bin/ming-ime", "--repair", "--json"] if self.native_shell
                else self.pkexec_cmd("ming-input-repair", "--user", USER, "--json"),
                "输入法修复"))
        diag_grp.add(self.button_row("问题诊断包", "把安装器、网络、驱动和启动日志打包到桌面。", bundle))
        diag_grp.add(self.button_row("错误反馈", "预览报告并保存到本机。在线发送须经本人确认。", upload))
        if shutil.which("ming-classic-mode"):
            diag_grp.add(self.button_row("经典轻量模式", "关闭模糊和重动画，更适合机械硬盘与老 CPU。", classic))
        diag_grp.add(self.button_row("磁盘健康", "按需读取 SATA、SAS 和 NVMe 磁盘的 SMART 状态，不开启常驻监控。", disk_health))
        diag_grp.add(self.button_row("修复输入法", "补齐缺失的拼音和中州韵配置，保留个人词库和自定义键位。"
                                     if self.native_shell else "备份旧 .xinputrc，恢复 Fcitx5 拼音/中州韵配置并避免 im-config 冲突。", input_repair))
        if shutil.which("ming-surface-support"):
            diag_grp.add(self.button_row("Surface 支持", "仅 Surface 设备需要；会添加 linux-surface 第三方源。", surface))

        raw_grp = Adw.PreferencesGroup(
            title="脱敏摘要",
            description="可复制或导出脱敏检查摘要。此操作不会自动上传。")
        box.append(raw_grp)
        export_raw = Gtk.Button(label="导出脱敏摘要")
        export_raw.connect("clicked", lambda _button: self.export_hardware_diagnostics(copy_only=False))
        copy_raw = Gtk.Button(label="复制脱敏摘要")
        copy_raw.connect("clicked", lambda _button: self.export_hardware_diagnostics(copy_only=True))
        raw_grp.add(self.button_row("导出脱敏摘要", "在桌面保存本机检测结果，你可以自行查看或分享。", export_raw))
        raw_grp.add(self.button_row("复制脱敏摘要", "仅复制经过脱敏的字段。", copy_raw))
        self.hardware_page = sc
        self.refresh_hardware_status()
        return sc

    def confirm_diagnostic_upload(self, _button):
        if os.path.isfile("/usr/local/bin/ming-feedback"):
            self.launch_first_available([["/usr/local/bin/ming-feedback"]], "无法打开错误反馈中心。")
            return
        dialog = Adw.MessageDialog(
            transient_for=self,
            heading="确认上报问题？",
            body="只会上传脱敏后的系统版本、硬件状态和错误日志，不会上传用户名、无线密码、SSID 或个人文件。")
        dialog.add_response("cancel", "取消")
        dialog.add_response("upload", "手动确认并上报")
        dialog.set_response_appearance("upload", Adw.ResponseAppearance.SUGGESTED)
        dialog.connect("response", lambda _dialog, response: self.start_diagnostic_upload()
                       if response == "upload" else None)
        dialog.present()

    def start_diagnostic_upload(self):
        self.run_helper(["ming-diagnostic-upload"], "诊断上报")

    def refresh_hardware_status(self):
        generation = self.hardware_probe_state.begin()
        self.hardware_refresh_button.set_sensitive(False)
        self.hardware_refresh_button.set_label("正在检测...")

        def done(snapshot, error):
            if not self.hardware_probe_state.accept(generation):
                return False
            if self.hardware_page.get_root() is not self:
                return False
            self.hardware_refresh_button.set_sensitive(True)
            self.hardware_refresh_button.set_label("刷新硬件信息")
            snapshot = snapshot or {"ok": False, "error": error or "未知错误", "devices": {}}
            broadcom = snapshot.get("broadcom") or {
                "action": "error", "error": "未返回 Broadcom 驱动状态。"}
            if not snapshot.get("ok"):
                message = "硬件状态读取失败：%s" % (snapshot.get("error") or "未知错误")
                self.hardware_summary_row.set_title("硬件状态读取失败")
                self.hardware_summary_row.set_subtitle(message)
                for title, row in (("显卡", self.hardware_graphics_row),
                                   ("声卡", self.hardware_audio_row),
                                   ("网络", self.hardware_network_row)):
                    row.set_title("%s — 失败" % title)
                    row.set_subtitle(message)
                self.apply_broadcom_status(broadcom)
                return False
            devices = snapshot["devices"]
            states = {"normal": "此项检查通过", "attention": "需检查", "failure": "检测失败",
                      "driver": "驱动已加载", "detected": "已识别", "unknown": "尚未验证",
                      "not_applicable": "不适用", "limited": "功能受限"}
            rows = (("graphics", "显卡", self.hardware_graphics_row),
                    ("audio", "声卡", self.hardware_audio_row),
                    ("network", "网络", self.hardware_network_row))
            for key, title, row in rows:
                card = devices.get(key) or {}
                state = states.get(card.get("state"), "注意")
                row.set_title("%s — %s" % (title, state))
                row.set_subtitle("型号：%s · 驱动：%s · 建议：%s" % (
                    card.get("model") or "未知", card.get("driver") or "未知",
                    card.get("recommendation") or "请查看兼容性报告或稍后重新检测。"))
            self.hardware_summary_row.set_title("硬件状态已更新")
            self.hardware_summary_row.set_subtitle("已读取显卡、声音与网络信息。可在兼容性报告里展开检查详情。")
            self.apply_broadcom_status(broadcom)
            return False

        run_task_async(hardware_status_snapshot, done)

    def export_hardware_diagnostics(self, copy_only):
        def done(snapshot, error):
            snapshot = snapshot or {"ok": False, "error": error or "无法导出硬件诊断。", "content": ""}
            if not snapshot.get("ok"):
                self.toast("导出脱敏摘要失败：%s" % snapshot.get("error"), "error")
                return False
            content = snapshot["content"]
            if copy_only:
                display = Gdk.Display.get_default()
                if not display:
                    self.toast("无法访问剪贴板；请使用“导出脱敏摘要”。", "warning")
                    return False
                display.get_clipboard().set(content)
                self.toast("脱敏摘要已复制到剪贴板。", "info")
                return False
            desktop = os.path.join(HOME, "Desktop")
            target_dir = desktop if os.path.isdir(desktop) else HOME
            target = os.path.join(target_dir, "ming-hardware-diagnostic.json")
            try:
                with open(target, "w", encoding="utf-8") as handle:
                    handle.write(content)
            except OSError as exc:
                self.toast("导出脱敏摘要失败：%s" % exc, "error")
                return False
            self.toast("脱敏摘要已导出到 %s。" % target, "info")
            return False

        run_task_async(hardware_export_snapshot, done)

    def read_broadcom_status(self):
        return read_broadcom_status_snapshot()

    def refresh_broadcom_status(self):
        self.refresh_hardware_status()

    def apply_broadcom_status(self, status):
        action = status.get("action", "error")
        model = status.get("model") or "未检测到 Broadcom 无线设备"
        module = status.get("active_module") or "none"
        pci_id = status.get("pci_id") or "未知"
        self.broadcom_action = None
        self.broadcom_row.set_title(model)
        self.broadcom_button.set_visible(False)
        self.broadcom_button.set_sensitive(False)
        self.broadcom_button.remove_css_class("suggested-action")

        if action == "install":
            self.broadcom_row.set_subtitle(
                "设备 ID %s，当前驱动 %s；未发现无线接口，可安装 ISO 内的离线兼容驱动。" % (pci_id, module))
            self.broadcom_button.set_label("安装 Broadcom 兼容驱动")
            self.broadcom_button.set_visible(True)
            self.broadcom_button.set_sensitive(True)
            self.broadcom_button.add_css_class("suggested-action")
            self.broadcom_action = "install"
        elif action == "restore":
            self.broadcom_row.set_subtitle(
                "当前已安装 Broadcom STA。恢复后将重新使用 Linux 内核开源驱动。")
            self.broadcom_button.set_label("恢复开源驱动")
            self.broadcom_button.set_visible(True)
            self.broadcom_button.set_sensitive(True)
            self.broadcom_button.remove_css_class("suggested-action")
            self.broadcom_action = "restore"
        elif action == "blocked_secure_boot":
            self.broadcom_row.set_subtitle(
                "设备受 STA 支持，但 Secure Boot 已开启或状态未知，不能加载未注册 MOK 的 DKMS 模块。")
            self.broadcom_button.set_label("Secure Boot 阻止安装")
            self.broadcom_button.set_visible(True)
            self.broadcom_button.set_sensitive(False)
        elif action == "none" and status.get("detected"):
            self.broadcom_row.set_subtitle(
                "无线接口工作正常，当前驱动 %s，无需更改。" % module)
        elif action == "unsupported" and status.get("detected"):
            self.broadcom_row.set_subtitle(
                "设备 ID %s 不在 Debian STA 推荐列表中，继续使用内核开源驱动。" % pci_id)
        elif action == "error":
            self.broadcom_row.set_subtitle(
                "暂时无法读取驱动状态：%s" % status.get("error", "未知错误"))
        else:
            self.broadcom_row.set_subtitle("没有需要处理的 Broadcom 无线设备。")

    def on_broadcom_action(self, _button):
        action = self.broadcom_action
        if action not in ("install", "restore"):
            return
        installing = action == "install"
        heading = "安装 Broadcom 兼容驱动？" if installing else "恢复开源驱动？"
        body = (
            "系统将校验 ISO 内的 Debian 驱动包，构建 wl 模块并更新 initramfs。"
            "当前网络模块不会被强制卸载，完成后需要重启。"
            if installing else
            "系统将卸载 Broadcom STA、移除其黑名单并重建 initramfs。完成后需要重启。"
        )
        dlg = Adw.MessageDialog(transient_for=self, heading=heading, body=body)
        dlg.add_response("cancel", "取消")
        dlg.add_response("apply", "确认执行")
        dlg.set_default_response("cancel")
        dlg.set_response_appearance("apply", Adw.ResponseAppearance.SUGGESTED)

        def on_response(_dialog, response):
            if response != "apply":
                return
            operation_generation = self.hardware_probe_state.begin()
            self.broadcom_button.set_sensitive(False)
            cmd = ["/usr/local/bin/ming-authorized-action", "broadcom", action]

            def done(rc, output, operation_error):
                if not self.hardware_probe_state.accept(operation_generation):
                    return False
                if self.hardware_page.get_root() is not self:
                    return False
                self.refresh_broadcom_status()
                if rc == 0:
                    self.toast("驱动操作完成，请重启电脑。日志：/var/log/ming-broadcom-driver.log")
                else:
                    detail = operation_error or output or "系统授权或驱动操作失败。"
                    if "/dev/tty" in detail or "textual authentication agent" in detail:
                        detail = "请在桌面授权弹窗中确认，当前无可用图形授权代理。"
                    self.toast("驱动操作未成功：%s 日志：/var/log/ming-broadcom-driver.log" % detail[:180])
                return False

            run_capture_async(cmd, timeout=120, on_done=done)

        dlg.connect("response", on_response)
        dlg.present()

    def on_surface_support(self, _button):
        dlg = Adw.MessageDialog(
            transient_for=self,
            heading="安装 Surface 支持？",
            body="系统将校验 linux-surface 官方公钥，添加固定软件源并安装专用内核。安装完成后需要重启；如果校验或安装失败，页面会明确显示失败原因。")
        dlg.add_response("cancel", "取消")
        dlg.add_response("apply", "确认执行")
        dlg.set_default_response("cancel")
        dlg.set_response_appearance("apply", Adw.ResponseAppearance.SUGGESTED)

        def on_response(_dialog, response):
            if response != "apply":
                return
            operation_generation = self.hardware_probe_state.begin()
            surface_button = _button
            surface_button.set_sensitive(False)
            command = ["/usr/local/bin/ming-authorized-action", "surface", "install"]

            def done(rc, output, operation_error):
                if not self.hardware_probe_state.accept(operation_generation):
                    return False
                surface_button.set_sensitive(True)
                if rc == 0:
                    self.toast("Surface 支持安装完成，请重启电脑。", "info")
                else:
                    detail = operation_error or output or "系统授权或 Surface 支持安装失败。"
                    if "/dev/tty" in detail or "textual authentication agent" in detail:
                        detail = "请在桌面授权弹窗中确认，当前无可用图形授权代理。"
                    self.toast("Surface 支持未安装：%s" % detail[:180], "error")
                return False

            run_capture_async(command, timeout=900, on_done=done)

        dlg.connect("response", on_response)
        dlg.present()

    def button_row(self, title, subtitle, button):
        row = Adw.ActionRow(title=title, subtitle=subtitle)
        button.set_valign(Gtk.Align.CENTER)
        row.add_suffix(button)
        return row

    def run_helper(self, cmd, title):
        self.toast("%s 已开始，完成后会显示结果或日志位置。" % title)
        run_async(cmd, on_done=lambda rc: self.toast("%s 已完成。" % title if rc == 0 else "%s 未成功完成，请查看弹出的日志或生成诊断包。" % title))

    def pkexec_cmd(self, *args):
        display = os.environ.get("DISPLAY", ":0")
        xauthority = os.environ.get("XAUTHORITY", os.path.join(HOME, ".Xauthority"))
        argv = list(args)
        if argv and "/" not in argv[0]:
            argv[0] = "/usr/local/bin/" + argv[0]
        return ["pkexec", "env", "DISPLAY=%s" % display, "XAUTHORITY=%s" % xauthority] + argv

    def launch_first_available(self, candidates, missing_text):
        for cmd in candidates:
            if shutil.which(cmd[0]):
                try:
                    subprocess.Popen(cmd)
                    return
                except OSError:
                    continue
        self.toast(missing_text, "warning")

    def add_tool(self, group, title, subtitle, program, *args):
        path = "/usr/local/bin/" + program
        button = Gtk.Button(label="打开")
        if os.access(path, os.X_OK):
            button.connect("clicked", lambda _: self.launch_first_available(
                [[path, *args]], "无法打开%s，请检查应用是否仍已安装。" % title))
        else:
            button.set_sensitive(False)
            subtitle = "此组件未安装或不可执行，请检查软件包。"
        group.add(self.button_row(title, subtitle, button))

    def open_printer_settings(self, _btn):
        candidates = [["system-config-printer"]]
        debian_gui = "/usr/share/system-config-printer/system-config-printer.py"
        if os.path.exists(debian_gui):
            candidates.append([debian_gui])
        candidates.append(["xdg-open", "http://localhost:631"])
        self.launch_first_available(candidates, "未找到打印机管理器。")

    # ---- 6. 一键还原系统（timeshift 回滚出厂快照） ----
    def build_restore(self):
        sc, box = self.page_scroller()
        if self.native_shell:
            backup = Adw.PreferencesGroup(title="文件备份与迁移")
            self.add_tool(backup, "备份与恢复 · 铭备", "备份个人文件，校验备份或恢复到新目录。", "ming-backup")
            self.add_tool(backup, "Windows 迁移助手", "从选定目录只读导入个人文件、书签和字体。",
                          "ming-backup", "--migrate")
            box.append(backup)
        if not os.access("/usr/local/sbin/ming-timeshift-restore", os.X_OK):
            group = Adw.PreferencesGroup(title="恢复与备份",
                description="当前系统没有可用的出厂快照还原工具。重装前请先把个人文件复制到外接设备，并确认备份可读。")
            box.append(group)
            files = Gtk.Button(label="打开我的存储")
            files.connect("clicked", lambda _b: self.launch_first_available(
                [["ming-files"]], "无法打开文件管理器。"))
            group.add(self.button_row("备份个人文件", "外接设备在文件管理器侧栏单独显示。", files))
            return sc
        grp = Adw.PreferencesGroup(title="系统还原",
                                   description="把系统恢复到出厂初始状态。个人文件（主目录）不受影响。")
        box.append(grp)

        info = Gtk.Label(
            label="Ming OS 在首次开机时自动创建了一个“出厂初始”系统快照。\n"
                  "如果系统变得不稳定或被误改，可一键回到那个干净状态。",
            xalign=0, wrap=True)
        info.set_margin_top(4)
        grp.add(info)

        reset_btn = Gtk.Button(label="恢复出厂设置")
        reset_btn.add_css_class("destructive-action")
        reset_btn.set_margin_top(16)
        reset_btn.connect("clicked", self.on_factory_reset)
        box.append(reset_btn)

        self.restore_status = Gtk.Label(label="", xalign=0, wrap=True)
        self.restore_status.set_margin_top(10)
        box.append(self.restore_status)
        return sc

    def on_factory_reset(self, _btn):
        dlg = Adw.MessageDialog(
            transient_for=self,
            heading="确认恢复出厂设置？",
            body="系统将回滚到出厂初始快照并自动重启。\n"
                 "已安装的软件和系统改动将被撤销，但您的个人文件会保留。\n\n此操作不可撤销。")
        dlg.add_response("cancel", "取消")
        dlg.add_response("reset", "确认恢复并重启")
        dlg.set_response_appearance("reset", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.set_default_response("cancel")
        dlg.connect("response", self.on_factory_reset_confirm)
        dlg.present()

    def on_factory_reset_confirm(self, _dlg, resp):
        if resp != "reset":
            return
        self.restore_status.set_label("正在准备回滚出厂快照…")
        # 找到 ming-factory 标签的快照并回滚（rsync 模式回滚后需重启）
        def line(l): self.restore_status.set_label(l)
        def done(rc):
            if rc == 0:
                self.restore_status.set_label("回滚完成，系统即将重启。")
                run(["pkexec", "systemctl", "reboot"])
            else:
                self.restore_status.set_label("回滚失败：未找到出厂快照或权限不足。")
        # timeshift 选择最早的 O(nboot/factory) 快照名
        run_async(["pkexec", "/usr/local/sbin/ming-timeshift-restore"],
                  on_line=line, on_done=done)

    # __PAGE_BUILDERS__


class MingSettingsApp(Adw.Application):
    def __init__(self):
        super().__init__(application_id="uno.scallion.MingSettings", flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.initial_page = None

    def do_command_line(self, command_line):
        argv = list(command_line.get_arguments()[1:])
        if len(argv) == 2 and argv[0] == "--page":
            self.initial_page = argv[1]
        self.activate()
        self.initial_page = None
        return 0

    def do_activate(self):
        win = self.get_active_window()
        if win is None:
            win = MingSettings(self, self.initial_page)
        elif self.initial_page:
            win.navigate_to_page(PAGE_ALIASES.get(self.initial_page, self.initial_page))
        win.present()


if __name__ == "__main__":
    if sys.argv[1:] == ["--restore-upgraded-wallpaper"]:
        if not Path("/etc/ming-update/account-migration.json").is_file():
            sys.exit(1)
        try:
            migrate_previous_wallpaper()
        except (OSError, ValueError, RuntimeError, MemoryError, RecursionError):
            # Leave missing media and unreadable settings intact for a later login.
            sys.exit(1)
        sys.exit(0)
    Adw.init()
    app = MingSettingsApp()
    app.run(sys.argv)
