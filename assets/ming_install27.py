#!/usr/bin/python3
"""Only choose a policy here. Calamares asks for the target and confirms every write."""
import os
from pathlib import Path
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk, Gio, Gdk, GLib


ART = Path("/usr/lib/ming-os/ming_shell/art27")
LANDSCAPE = Path("/usr/share/backgrounds/ming/terrace.png")
STYLE = """
window.ming-install { background: white; border-radius: 21px; }
.wizard { background: #ffffff; color: #183832; font: 14px "Noto Sans CJK SC", sans-serif; }
.wizard .hint { color: #516e65; }
.wizard .rail { background: #e2f4eb; }
.wizard .brand { font-weight: 700; font-size: 19px; }
.wizard .brand-note { color: #496962; font-size: 13px; }
.wizard .step { color: #47665e; font-size: 15px; padding: 0 13px; border-radius: 14px; }
.wizard .step.current { color: #056d54; font-weight: 700; background: white;
    box-shadow: 0 3px 11px rgba(12,76,62,.05); }
.wizard .step-number { border-radius: 50%; font-size: 13px; min-height: 24px; min-width: 24px;
    border: 1px solid #8eada3; }
.wizard .current .step-number { background: #087358; color: white; border-color: #087358; }
.wizard .headline { font-weight: 700; font-size: 27px; }
.wizard .lead { font-size: 14px; color: #506c65; }
.wizard .boot { background: white; border: 1px solid #cedfd8; border-radius: 13px; padding: 0 16px; }
.wizard .strong { font-weight: 650; }
.wizard .choice { margin: 0; padding: 10px 18px; border-radius: 16px; border: 1px solid #cbded7;
    color: #183832; background: white; }
.wizard .choice:hover { background: #f6fbf8; border-color: #6aae97; }
.wizard .choice:checked { background: #effaf5; border-color: #0c8868;
    box-shadow: inset 0 0 0 1px #0c8868; }
.wizard .choice radio { min-width: 17px; min-height: 17px; margin: 0 0 0 10px; }
.wizard .choice:checked radio { background: #087358; color: white; border-color: #087358; }
.wizard .choice-title { font-size: 16px; font-weight: 700; }
.wizard .choice-badge { color: #45645d; background: #ecf3f0; padding: 12px; border-radius: 15px; }
.wizard .choice:checked .choice-badge { color: #087358; background: #d2eee3; }
.wizard .danger { color: #a33d13; }
.wizard .notice { background: #f2f7f5; border-radius: 14px; padding: 9px 16px; }
.wizard .notice image { color: #087358; }
.wizard button { color: #25453e; background: transparent; border: none; box-shadow: none;
    padding: 0 10px; border-radius: 11px; min-height: 34px; }
.wizard button:hover { background: #e8f5ef; }
.wizard .installer-bar button { color: #48645e; font-weight: 500; }
.wizard .primary { background: #087358; color: white; font-weight: 700; }
.wizard .primary:hover { background: #065d49; }
.wizard .primary:disabled { background: #d4e5df; color: #425f56; opacity: 1; }
.wizard button:focus-visible, .wizard .choice:focus-visible {
    outline: 2px solid #067259; outline-offset: 2px; }
.wizard .footer { border-top: 1px solid #d6e6df; padding-top: 17px; }
.wizard.compact { font-size: 13px; }
.wizard.compact .headline { font-size: 21px; }
.wizard.compact .lead { font-size: 13px; }
.wizard.compact .choice { padding: 5px 12px; border-radius: 12px; }
.wizard.compact .choice-title { font-size: 14px; }
.wizard.compact .choice-badge { padding: 8px; border-radius: 11px; }
.wizard.compact .boot { padding: 0 12px; }
.wizard.compact .notice { padding: 6px 12px; }
.wizard.compact .footer { padding-top: 7px; }
.wizard.compact button { min-height: 30px; }
"""


def _media_version():
    try:
        version = Path("/etc/ming-version").read_text(encoding="ascii").strip()
    except FileNotFoundError:
        # The uninstalled GTK preview has no media or version file.
        return "27.0.0"
    except (OSError, UnicodeError):
        return "27"
    return version if version in ("27.0.0", "27.0.1", "27.0.2") else "27"


MEDIA_VERSION = _media_version()


def _label(value, style="", *, wrap=False):
    label = Gtk.Label(label=value, xalign=0, wrap=wrap)
    if style:
        label.add_css_class(style)
    return label


def _icon(name, size, art=None):
    if art and (ART / art).is_file():
        image = Gtk.Image.new_from_file(str(ART / art))
    else:
        image = Gtk.Image.new_from_icon_name(name)
    image.set_pixel_size(size)
    image.set_valign(Gtk.Align.CENTER)
    image.set_halign(Gtk.Align.CENTER)
    return image


def _button_content(glyph, title):
    row = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
    row.append(_icon(glyph, 16))
    row.append(_label(title))
    return row


def _sidebar():
    # 背景单独分配，壁纸原始尺寸不能撑大步骤栏。
    rail = Gtk.Overlay(width_request=252, hexpand=False)
    background = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    background.add_css_class("rail")
    scenery = Gtk.Box(height_request=362, vexpand=True, valign=Gtk.Align.END)
    scenery.add_css_class("landscape")
    background.append(scenery)
    rail.set_child(background)
    steps = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6,
                    margin_top=32, margin_start=24, margin_end=24)
    brand = Gtk.Box(spacing=11, margin_start=10, margin_bottom=29)
    brand.append(_icon("computer-symbolic", 41, "app-mark.svg"))
    name = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
    name.append(_label("Ming OS", "brand"))
    name.append(_label(f"{MEDIA_VERSION}  安装向导", "brand-note"))
    brand.append(name)
    steps.append(brand)
    for index, title in enumerate(("安装方式", "选择磁盘", "确认安装", "安装系统", "安装完成", "首次登录"), 1):
        row = Gtk.Box(spacing=13, height_request=51)
        row.add_css_class("step")
        if index == 1:
            row.add_css_class("current")
        number = Gtk.Label(label=str(index), valign=Gtk.Align.CENTER)
        number.add_css_class("step-number")
        row.append(number)
        row.append(_label(title))
        steps.append(row)
    rail.add_overlay(steps)
    return Gtk.WindowHandle(child=rail)


def _help():
    help_button = Gtk.MenuButton(always_show_arrow=False)
    help_button.set_child(_button_content("help-about-symbolic", "安装帮助"))
    help_button.update_property([Gtk.AccessibleProperty.LABEL], ["安装帮助"])
    body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, width_request=290,
                   margin_start=10, margin_end=10, margin_top=8, margin_bottom=8)
    for title, detail in (
            ("想保留原有系统", "选择手动分区，编辑已有 ext4 分区（至少 16 GiB），将挂载点设为 /，或从空闲空间新建分区。安装会写入所选根分区；不要格式化需要保留的分区。UEFI 下将同一磁盘的 EFI 分区挂载到 /boot/efi，不要格式化 EFI 分区。"),
            ("准备全新安装", "只在确认目标磁盘上的所有数据都不再需要时选择清空。请先备份文件。"),
            ("还没准备好", "点击“继续试用”返回桌面，可稍后重新打开安装向导。")):
        body.append(_label(title, "strong"))
        body.append(_label(detail, wrap=True))
    help_button.set_popover(Gtk.Popover(child=body))
    return help_button


def _choice(title, detail, glyph, compact, destructive=False):
    choice = Gtk.CheckButton(height_request=60 if compact else 86)
    choice.add_css_class("choice")
    # 保留原生单选、Tab、方向键和读屏语义，让整张卡片成为一个可点击项。
    choice.set_direction(Gtk.TextDirection.RTL)
    row = Gtk.Box(spacing=12 if compact else 16, hexpand=True, valign=Gtk.Align.CENTER)
    row.set_direction(Gtk.TextDirection.LTR)
    icon = _icon(glyph, 20 if compact else 24)
    icon.add_css_class("choice-badge")
    row.append(icon)
    labels = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2 if compact else 4, hexpand=True)
    labels.append(_label(title, "choice-title", wrap=True))
    labels.append(_label(detail, "danger" if destructive else "hint", wrap=True))
    row.append(labels)
    choice.set_child(row)
    choice.update_property([Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION],
                           [title, detail])
    return choice


def build_page(window, compact, uefi, graphics_hint):
    style = STYLE
    if not compact and LANDSCAPE.is_file():
        style += """
        .wizard .landscape {
            background-image: linear-gradient(to bottom, #e2f4eb 0%, rgba(226,244,235,.88) 31%,
                rgba(226,244,235,.60) 62%, rgba(226,244,235,.10) 100%), url("__TERRACE__");
            background-size: cover; background-position: 71% 55%;
        }
        """.replace("__TERRACE__", LANDSCAPE.as_uri())
    css = Gtk.CssProvider()
    css.load_from_data(style.encode("utf-8"))
    Gtk.StyleContext.add_provider_for_display(window.get_display(), css, 650)
    outer = Gtk.Box()
    outer.add_css_class("wizard")
    outer.set_overflow(Gtk.Overflow.HIDDEN)
    window.add_css_class("ming-install")
    window.set_content(outer)
    if compact:
        outer.add_css_class("compact")
    else:
        outer.append(_sidebar())

    inset = 16 if compact else 39
    right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True,
                    margin_start=inset, margin_end=inset)
    outer.append(right)
    toolbar = Gtk.Box(spacing=4, height_request=32 if compact else 38, margin_top=4 if compact else 10)
    toolbar.add_css_class("installer-bar")
    if compact:
        toolbar.append(_icon("computer-symbolic", 24, "app-mark.svg"))
        toolbar.append(_label("Ming OS  27", "strong"))
    toolbar.append(Gtk.Box(hexpand=True))
    import runpy
    disks = runpy.run_path(str(Path(__file__).with_name("ming_disk_preview.py")))
    toolbar.append(disks["disk_button"](Gtk, GLib))
    toolbar.append(_help())
    close = Gtk.Button(child=_icon("window-close-symbolic", 16), tooltip_text="关闭安装向导")
    close.update_property([Gtk.AccessibleProperty.LABEL], ["关闭安装向导"])
    close.connect("clicked", lambda *_: window.close())
    toolbar.append(close)
    right.append(Gtk.WindowHandle(child=toolbar))

    # 640×480、文字放大时仅滚动正文。试用与下一步按钮始终留在窗口内。
    scroll = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                vscrollbar_policy=Gtk.PolicyType.AUTOMATIC)
    right.append(scroll)
    body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, margin_top=3 if compact else 12,
                   margin_bottom=6, valign=Gtk.Align.START)
    scroll.set_child(body)
    heading = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1 if compact else 5,
                      height_request=50 if compact else 72)
    heading.append(_label("选择安装方式", "headline"))
    heading.append(_label("下一步选择目标磁盘。整盘安装至少需要 26 GiB。", "lead", wrap=True))
    body.append(heading)
    boot = Gtk.Box(spacing=9, height_request=34 if compact else 52, margin_top=5 if compact else 16)
    boot.add_css_class("boot")
    boot.append(_icon("computer-symbolic", 18))
    boot.append(_label("启动方式", "strong"))
    boot.append(_label("UEFI" if uefi else "传统 BIOS", "hint"))
    boot.append(Gtk.Box(hexpand=True))
    if graphics_hint:
        boot.append(_label(graphics_hint, "hint", wrap=True))
    body.append(boot)

    preserve = _choice("保留现有系统，手动分区", "可选空闲空间或已有 ext4 分区（至少 16 GiB），不支持大版本双槽升级。",
                       "view-grid-symbolic", compact)
    erase = _choice("清空所选磁盘，安装 Ming OS", "删除所选盘全部数据。自动建号，首次开机设置密码。",
                    "drive-harddisk-symbolic", compact, destructive=True)
    erase.set_group(preserve)
    preserve.set_margin_top(6 if compact else 18)
    erase.set_margin_top(6 if compact else 12)
    body.append(preserve)
    body.append(erase)
    warning = Gtk.Box(spacing=10, height_request=54 if compact else 72,
                      margin_top=7 if compact else 18)
    warning.add_css_class("notice")
    warning.append(_icon("security-high-symbolic", 19))
    notice = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, valign=Gtk.Align.CENTER)
    notice.append(_label("请先备份重要文件", "strong"))
    notice.append(_label("下一步选盘并确认。首次设置密码前，请保管好设备。", "hint", wrap=True))
    warning.append(notice)
    body.append(warning)
    msg = _label("", "danger", wrap=True)
    msg.set_visible(False)
    right.append(msg)
    footer = Gtk.Box(spacing=12, margin_bottom=10 if compact else 48)
    footer.add_css_class("footer")
    trial = Gtk.Button(label="继续试用", height_request=36 if compact else 44)
    trial.connect("clicked", lambda *_: window.close())
    footer.append(trial)
    footer.append(Gtk.Box(hexpand=True))
    go = Gtk.Button(sensitive=False, width_request=128 if compact else 150)
    action = Gtk.Box(spacing=9, halign=Gtk.Align.CENTER)
    action.append(_label("选择安装位置"))
    action.append(_icon("go-next-symbolic", 16))
    go.set_child(action)
    go.update_property([Gtk.AccessibleProperty.LABEL], ["选择安装位置"])
    go.add_css_class("primary")
    footer.append(go)
    right.append(footer)
    return preserve, erase, go, msg


def _center_on_first_map(window, monitor):
    """只在首次映射定位。交给 WM 管理，不抢焦点、不在切屏或拖动后重新居中。"""
    if not monitor:
        return

    last_size = None

    def move(widget, clock):
        nonlocal last_size
        if not window.get_mapped():
            return False
        # map 时 GTK 仍可能只分配了 1×1 的原生表面。按帧等候真实分配，
        # 连续两次一致后仅移动一次；不在后续 resize 或用户拖动时重新定位。
        surface = widget.get_surface()
        size = surface.get_width(), surface.get_height()
        if min(size) < 100 or widget.get_width() < 100 or widget.get_height() < 100:
            return True
        if size != last_size:
            last_size = size
            return True
        try:
            import ctypes as c
            gi.require_version("GdkX11", "4.0")
            from gi.repository import GdkX11
            if not isinstance(surface, GdkX11.X11Surface):
                return False
            bounds = monitor.get_geometry()
            work = monitor.get_workarea() if hasattr(monitor, "get_workarea") else bounds
            # 自动启动时桌面栏可能尚未写入工作区。沿用 Live 桌面的逻辑像素预留。
            reserve = 56 if bounds.width < 720 else 64 if bounds.width < 1160 or bounds.height < 680 else 76
            height = work.height if work.height < bounds.height else bounds.height - reserve
            x = work.x + max(0, (work.width - size[0]) // 2)
            y = work.y + max(0, (height - size[1]) // 2)
            scale = window.get_scale_factor()
            xid = GdkX11.X11Surface.get_xid(surface)
            if not xid:
                return False
            window.get_display().sync()
            lib = c.CDLL("libX11.so.6")
            lib.XOpenDisplay.argtypes = [c.c_char_p]
            lib.XOpenDisplay.restype = c.c_void_p
            lib.XMoveWindow.argtypes = [c.c_void_p, c.c_ulong, c.c_int, c.c_int]
            lib.XCloseDisplay.argtypes = [c.c_void_p]
            display = lib.XOpenDisplay(None)
            if display:
                try:
                    lib.XMoveWindow(display, xid, x * scale, y * scale)
                finally:
                    lib.XCloseDisplay(display)
        except (ImportError, ValueError, AttributeError, OSError, GLib.Error):
            # 非 X11 或缺少定位接口时继续使用窗口管理器的默认位置。
            pass
        return False

    def mapped(widget):
        widget.disconnect(handler)
        widget.add_tick_callback(move)

    handler = window.connect("map", mapped)


def _selected(preserve, erase):
    checked = [item for item in (preserve, erase) if item.get_active()]
    if len(checked) != 1:
        return None
    choice = checked[0]
    if not choice.get_visible() or not choice.get_mapped() or not choice.is_sensitive():
        return None
    return choice


def activate(app, dispatch=None):
    if app.get_active_window():
        app.get_active_window().present()
        return
    w = Adw.ApplicationWindow(application=app, title=f"安装 Ming OS {MEDIA_VERSION} · 青岚流光")
    monitor = Gdk.Display.get_default().get_monitors().get_item(0)
    area = monitor.get_geometry() if monitor else None
    compact = bool(area and (area.width < 980 or area.height < 704))
    if compact:
        w.set_default_size(max(360, min(690, area.width - 24)),
                           max(320, min(530, area.height - 92)))
    else:
        w.set_default_size(960, 628)
        w.set_size_request(960, 628)
        w.set_resizable(False)
    uefi = Path("/sys/firmware/efi").exists()
    graphics_hint = ""
    if "ming.graphics=compat" in Path("/proc/cmdline").read_text().split():
        if os.environ.get("GSK_RENDERER") == "cairo" and os.environ.get("MING_UI_RENDER_MODE") == "boot":
            graphics_hint = "兼容图形模式已启用 · 软件绘制（Cairo）"
        else:
            graphics_hint = "兼容图形启动 · 请在显示设置中查看当前绘制方式。"
    preserve, erase, go, msg = build_page(w, compact, uefi, graphics_hint)
    _center_on_first_map(w, monitor)
    running = False

    def sync(*_):
        go.set_sensitive(not running and _selected(preserve, erase) is not None)

    for item in (preserve, erase):
        for signal in ("toggled", "notify::visible", "notify::sensitive", "map", "unmap"):
            item.connect(signal, sync)

    def failed():
        nonlocal running
        running = False
        msg.set_text("安装程序未能启动或已退出。请重试。")
        msg.set_visible(True)
        w.present()
        sync()

    def begin(*_):
        nonlocal running
        if (dispatch is None or running or not w.get_mapped() or not go.get_mapped()
                or not go.is_sensitive() or _selected(preserve, erase) is None):
            return
        running = True
        go.set_sensitive(False)
        mode = "dual_boot_preserve" if preserve.get_active() else ("blank_ab" if uefi else "legacy_mbr")
        if not dispatch(w, mode, failed):
            failed()

    go.connect("clicked", begin)
    w.present()
