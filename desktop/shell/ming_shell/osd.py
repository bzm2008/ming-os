#!/usr/bin/env python3
# 职责：OSD —— 音量/亮度等瞬时浮层。自绘圆角卡片，2 秒自动消失；
#       不抢焦点、不进任务栏、WM 不管（override-redirect）。
# 契约：docs/design/ming-desktop-dbus-api.md §1.6（os.ming.Shell1 的 ShowOSD）
#       docs/design/ming-desktop-config-schema.md §1.11（shell.osd_* 快捷键动作与步长）
# 状态：M7 —— 此前本文件是骨架注释，apply_show_osd() 恒返回 False。
# 负责人：ming-shell（桌面外壳）
#
# --- 为什么之前一直是骨架，以及这次为什么能做了 ---
#
# 第三方复核（REVIEW-M1toM5.md）点名："按音量键，屏幕毫无反应"。
# 两端都断：WM 不 grab XF86 键（断点①）、本文件不画（断点②）。
# 现在两端都补上了：
#   · WM：grab XF86Audio* / XF86MonBrightness* → 写 $XDG_RUNTIME_DIR/ming/osd-request
#   · 本文件：读请求 → 算数值 → 画浮层
#
# --- 三个必须守住的约束 ---
#
# 1) **不抢焦点**：OSD 弹出时用户可能正在打字，抢焦点会把字丢到浮层里。
#    做法是 override-redirect（WM 不 manage 它，X11 不会给它焦点）。
#    ⚠ GTK4 的 Python 绑定**没有**暴露 override_redirect，只能直发 Xlib
#      （ming_shell/x11.py:set_override_redirect）。时序必须是
#      realize → 设 OR → 设窗口类型 → present —— X11 只在 **map 时** 读 OR。
#      这与 notifications.py 的时序完全一致（那边是同一类窗口）。
#
# 2) **重复触发要重置计时器，不是叠加**：连按音量键时浮层应该"停在那里刷数字"，
#    而不是越按越多、或闪一下又消失。所以 show() 每次都先撤旧的 timeout 源。
#
# 3) **不许返回假的成功**：画不出来就返回 False + 记日志。
#    这是本项目反复出现的坏模式（apply_show_osd 曾经恒 False 但日志说 ok）。
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")

from gi.repository import Gdk, GLib, Gtk, Pango   # noqa: E402

from . import osd_model as model           # noqa: E402
from . import x11 as x11_mod               # noqa: E402

#: OSD 卡片宽度（px）。高度由内容撑开。
OSD_WIDTH = 260

#: 距屏幕底边的距离（px）。放在底部居中而不是正中：
#: 正中会挡住用户正在看的窗口内容，底部是"余光能扫到又不挡事"的位置。
BOTTOM_MARGIN = 96


def _log(message):
    """与 app.py / dock.py 同签名的单参数日志（多传参数会 TypeError ——
    tonight panel.py 就因此崩过，见 1e082f9 的教训）。"""
    try:
        print("[ming-shell] %s" % (message,), flush=True)
    except Exception:                          # noqa: BLE001
        pass


class Osd:
    """音量/亮度浮层。**单例复用窗口**，不要每次 show 都新建 ——
    新建会重新走一遍 realize/OR，连按时会看到窗口位置抖动。"""

    def __init__(self, application=None, tokens=None):
        self.application = application
        self.tokens = tokens
        self.window = None
        self._xid = 0
        self._timeout_source = None
        self._icon = None
        self._title = None
        self._value = None
        self._built = False

    # -- 建窗口 --------------------------------------------------------
    def _build(self):
        """创建 Gtk.Window（无边框、不进任务栏、不抢焦点）。只建一次。"""
        window = Gtk.Window()
        window.set_decorated(False)
        window.set_resizable(False)
        window.set_default_size(OSD_WIDTH, -1)
        window.set_can_focus(False)            # 焦点保证之一（真正保证是 OR）
        window.add_css_class("ming-osd")
        window.set_title("Ming 屏幕提示")

        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        box.add_css_class("ming-osd-body")

        self._icon = Gtk.Image()
        self._icon.set_pixel_size(22)
        self._icon.add_css_class("ming-osd-icon")
        self._icon.set_valign(Gtk.Align.CENTER)
        box.append(self._icon)

        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        text.set_valign(Gtk.Align.CENTER)
        text.set_hexpand(True)
        self._title = Gtk.Label()
        self._title.add_css_class("ming-osd-title")
        self._title.set_halign(Gtk.Align.START)
        self._title.set_ellipsize(Pango.EllipsizeMode.END)
        self._title.set_max_width_chars(18)
        self._title.set_xalign(0)
        text.append(self._title)
        self._meter = Gtk.ProgressBar()
        text.append(self._meter)
        self._value = Gtk.Label()
        self._value.add_css_class("ming-osd-value")
        self._value.set_halign(Gtk.Align.START)
        self._value.set_valign(Gtk.Align.CENTER)
        box.append(text)
        box.append(self._value)

        window.set_child(box)
        self.window = window
        self._built = True

    def _lookup_xid(self):
        """从 GdkX11 表面取 X11 window id；失败返回 0。"""
        surface = self.window.get_surface()
        if surface is None:
            return 0
        try:
            gi.require_version("GdkX11", "4.0")
            from gi.repository import GdkX11
        except (ValueError, ImportError):
            return 0
        try:
            return GdkX11.X11Surface.get_xid(surface) or 0
        except Exception:                      # noqa: BLE001
            return 0

    def _screen_size(self):
        """屏幕宽高。拿不到就退 (800, 600) —— 只影响浮层落点，不影响功能。"""
        display = Gdk.Display.get_default()
        if display is None:
            return 0, 0, 800, 600
        try:
            monitors = display.get_monitors()
            if monitors is not None and monitors.get_n_items() > 0:
                geo = monitors.get_item(0).get_geometry()
                return geo.x, geo.y, geo.width, geo.height
        except Exception:                      # noqa: BLE001
            pass
        return 0, 0, 800, 600

    # -- 展示 ----------------------------------------------------------
    def show(self, kind, value, *, error="", device=""):
        """显示浮层。返回 True = 真的画了（不是"消息发出去了"）。

        `kind` 必须是契约 §1.6 的冻结名；未知 kind 返回 False 并记日志 ——
        **不画一个空卡片假装成功**。
        """
        if not model.title_for(kind) and model.label_for(kind, value) == "":
            # 两种都空 = 这个 kind 我们不认识（screenshot 之类本版本不画）
            _log("osd: 未知或本版本不显示的 kind=%r" % (kind,))
            return False
        try:
            if not self._built:
                self._build()
            title = model.title_for(kind)
            label = model.label_for(kind, value)
            meter = kind in ("brightness", "volume") and not error
            self._meter.set_visible(meter)
            if meter:
                self._meter.set_fraction(model.clamp_percent(value) / 100)
            if error:
                title, label = error, ""
            elif device:
                title += " · " + device
            self._title.set_wrap(bool(error))
            self._title.set_ellipsize(Pango.EllipsizeMode.NONE if error else Pango.EllipsizeMode.END)
            self._title.set_text(title)
            self._value.set_text(label)
            self._title.set_visible(bool(title))
            self._value.set_visible(bool(label))
            try:
                self._icon.set_from_icon_name(
                    model.icon_name_for(kind, value))
            except Exception:                  # noqa: BLE001 - 图标缺失不影响浮层
                pass

            # Xlib uses a separate connection. Flush window creation before
            # setting override-redirect, and keep the existing XID on repeats.
            if not self.window.get_visible():
                self.window.realize()
                self.window.get_display().sync()
                xid = self._lookup_xid()
                if not xid or not x11_mod.set_override_redirect(xid):
                    _log("osd: 无法设置 override-redirect，已取消显示。")
                    return False
                self._xid = xid
                x11_mod.set_window_type(xid)
                self.window.set_visible(True)
                self._place()
            GLib.idle_add(self._place_after_layout)
            self._arm_timeout()
            return True
        except Exception as exc:               # noqa: BLE001
            _log("osd: 绘制失败 %s: %s" % (type(exc).__name__, exc))
            return False

    def _place_after_layout(self):
        if self.window and self.window.get_visible():
            self._place()
        return False

    def _place(self):
        """底部居中。GTK4 没有 set_position，走 X11 的 XMoveResizeWindow。"""
        if not self._xid:
            return False
        left, top, width, height = self._screen_size()
        w = max(1, self.window.get_width() or OSD_WIDTH)
        h = max(1, self.window.get_height() or 72)
        x = left + max(0, (width - w) // 2)
        y = top + max(0, height - h - BOTTOM_MARGIN)
        scale = self.window.get_scale_factor()
        try:
            return x11_mod.move_resize(self._xid, x * scale, y * scale, w * scale, h * scale)
        except Exception:                      # noqa: BLE001
            return False

    def _arm_timeout(self):
        """（重新）arm 2 秒消失。连按时重置，不叠加。"""
        self._disarm_timeout()
        self._timeout_source = GLib.timeout_add(
            model.VISIBLE_MS, self._on_timeout)

    def _disarm_timeout(self):
        if self._timeout_source is not None:
            try:
                GLib.source_remove(self._timeout_source)
            except Exception:                  # noqa: BLE001 - 源可能已销毁
                pass
            self._timeout_source = None

    def _on_timeout(self):
        self._timeout_source = None
        self.hide()
        return False                           # GLib.SOURCE_REMOVE

    def hide(self):
        """收起浮层。窗口复用，只 unmap —— 销毁会重新付一遍 realize 成本。"""
        self._disarm_timeout()
        if self.window is not None:
            try:
                self.window.set_visible(False)
            except Exception:                  # noqa: BLE001
                pass

    def stop(self):
        """彻底关闭（do_shutdown 调用）。"""
        self.hide()
        self.window = None
        self._built = False
