#!/usr/bin/env python3
"""ming-terminal —— Ming OS 自研终端（GTK4 + VTE）。

职责：提供一个最小可用、**必须有关闭键**的终端模拟器。
      （26.4.x 用的是系统预装的 xfce4-terminal，换栈后不可用；用户最初的
      抱怨之一是"终端没有关闭键"——本文件把这条彻底解决。）

契约：
  - docs/design/ming-desktop-config-schema.md §5（设计令牌；配色走 tokens）
  - 终端本身契约未规定形态，属 M4 自研决定（见交付说明）

设计约束：
  - **2 GB 内存地板机** → 不加载 VTE 之外的重依赖，不预建多余窗口。
  - **关闭键三条路径**（用户抱怨的正解）：
      ① 标题栏显式关闭按钮
      ② Ctrl+Shift+W 快捷键
      ③ VTE child-exited 信号 → 窗口自动关闭（跑完 exit 不留空壳窗口）
  - 令牌：GTK < 4.16 读 tokens-gtk414.css（无 :root/var()），否则读 tokens.css。
    两者都缺失时用 GTK 默认配色并记一行 stderr —— 不因缺令牌而无法启动。

状态：M4 第 1 步（最小可用；多标签/缩放留给后续）。
"""

import os
import importlib.util
import sys
import traceback

import gi
from gi.repository import GLib

# The launcher is ming-term but the pinned entry is ming-terminal.desktop.
# GDK derives WM_CLASS on import, before the first window is realized.
if __name__ == "__main__" or os.path.basename(sys.argv[0]) == "ming-term":
    GLib.set_prgname("ming-terminal")

gi.require_version("Gtk", "4.0")
gi.require_version("Vte", "3.91")
gi.require_version("Pango", "1.0")

from gi.repository import Gio, Gtk, Pango, Vte  # noqa: E402

APP_ID = "os.ming.Terminal"
APP_NAME = "Ming 终端"

# VTE 用的默认字号（pt）。令牌里有 font-size-body（14px）但 VTE 要的是
# 点值且需等宽字体，故这里只做合理缺省，令牌接入留给后续步骤（见交付说明）。
DEFAULT_FONT = "Monospace 11"

# 80x24 字符的近似像素尺寸（等宽字体 11pt 约 8x18 px）。
COLS, ROWS = 80, 24
CELL_W, CELL_H = 8, 18

ACCEL_CLOSE = ["<Control><Shift>w"]
ACCEL_COPY = ["<Control><Shift>c"]
ACCEL_PASTE = ["<Control><Shift>v"]


def _log(msg):
    """极简日志：写 stderr。终端是排障入口，不能因为日志框架缺失而静默。"""
    sys.stderr.write("[ming-terminal] %s\n" % (msg,))
    sys.stderr.flush()


# --------------------------------------------------------------------------
# 令牌：只做"能找到就加载"，找不到不影响启动
# --------------------------------------------------------------------------


def _tokens_css_path(home=None):
    """返回该用的 tokens CSS 路径（GTK 版本决定），找不到返回 None。

    GTK >= 4.16 支持 :root + var()；更早的版本两者都不支持，必须用
    tokens-gtk414.css（@define-color 字面值形态）。这个分叉不是可选的：
    在 4.14 上加载 tokens.css 会刷一屏 `Unknown name of pseudo-class`。
    """
    cache = os.path.join(home or os.path.expanduser("~"), ".cache", "ming")
    modern = os.path.join(cache, "tokens.css")
    legacy = os.path.join(cache, "tokens-gtk414.css")
    gtk_major, gtk_minor = Gtk.get_major_version(), Gtk.get_minor_version()
    prefer_modern = (gtk_major, gtk_minor) >= (4, 16)
    order = (modern, legacy) if prefer_modern else (legacy, modern)
    for path in order:
        if os.path.isfile(path):
            return path
    return None


def load_tokens(display=None):
    """把 tokens CSS 挂到默认 display 上。返回加载到的路径或 None。"""
    path = _tokens_css_path()
    if path is None:
        _log("tokens CSS 未找到（~/.cache/ming/）—— 用 GTK 默认配色启动")
        return None
    provider = Gtk.CssProvider()
    try:
        provider.load_from_path(path)
    except GLib.Error as exc:
        _log("tokens 加载失败 %s: %s —— 用 GTK 默认配色" % (path, exc.message))
        return None
    Gtk.StyleContext.add_provider_for_display(
        display or Gtk.Widget.get_display(None) or _default_display(),
        provider,
        Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
    )
    return path


def _default_display():
    from gi.repository import Gdk  # 延迟 import：只有真要加载 CSS 时才需要

    return Gdk.Display.get_default()


# --------------------------------------------------------------------------
# 关闭键的三条路径
# --------------------------------------------------------------------------


def make_close_button(window):
    """路径 ①：标题栏显式关闭按钮。

    这是"终端没有关闭键"抱怨的最直接解法 —— 不能只靠快捷键，
    因为小白不知道快捷键，也不会想到去点窗口管理器的装饰（我们用的是
    SSD 标题栏，按钮必须在标题栏里看得见）。
    """
    button = Gtk.Button()
    button.set_icon_name("window-close-symbolic")
    button.set_tooltip_text("关闭终端 (Ctrl+Shift+W)")
    button.add_css_class("flat")
    button.connect("clicked", lambda _b: window.close())
    return button


def make_header_bar(window):
    """组装 HeaderBar：左边标题、右边关闭按钮。"""
    header = Gtk.HeaderBar()
    title = Gtk.Label(label=APP_NAME)
    title.add_css_class("title")
    header.set_title_widget(title)
    header.pack_end(make_close_button(window))
    return header


def install_actions(app, window):
    """路径 ②：Ctrl+Shift+W / 复制 / 粘贴 走 Gio.SimpleAction。

    用 action + accel 而不是 key controller：GTK 会把 accelerators 显示在
    菜单/提示里，而且不会被 VTE 的键盘处理吞掉。
    """

    def _close(_a, _p):
        window.close()

    close_action = Gio.SimpleAction.new("close", None)
    close_action.connect("activate", _close)
    app.add_action(close_action)
    app.set_accels_for_action("app.close", ACCEL_CLOSE)

    terminal = window.terminal

    def _copy(_a, _p):
        terminal.copy_clipboard_format(Vte.Format.TEXT)

    def _paste(_a, _p):
        terminal.paste_clipboard()

    for name, handler, accels in (
        ("copy", _copy, ACCEL_COPY),
        ("paste", _paste, ACCEL_PASTE),
    ):
        action = Gio.SimpleAction.new(name, None)
        action.connect("activate", handler)
        app.add_action(action)
        app.set_accels_for_action("app.%s" % name, accels)


def wire_child_exited(terminal, window):
    """路径 ③：VTE 的 child-exited → 关闭窗口。

    这条是"跑完 exit 之后留一个死窗口"的正解：终端的子进程（shell）退出后
    窗口没有存在意义，自动关掉比让用户再点一次关闭更符合直觉。
    """
    terminal.connect("child-exited", lambda _t, _status: window.close())


# --------------------------------------------------------------------------
# 窗口
# --------------------------------------------------------------------------


class TerminalWindow(Gtk.ApplicationWindow):
    def __init__(self, application):
        super().__init__(application=application, title=APP_NAME)
        self.set_icon_name("ming-terminal")
        self.set_default_size(COLS * CELL_W, ROWS * CELL_H)

        header = make_header_bar(self)
        self.set_titlebar(header)
        try:
            spec = importlib.util.spec_from_file_location(
                "ming_window_controls", "/usr/local/lib/ming-os/ming-cursors27/window_controls.py")
            csd = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(csd)
            csd.attach(self, header, gtk_only=True)
        except (ImportError, OSError, AttributeError, TypeError):
            pass

        self.terminal = Vte.Terminal()
        self.terminal.set_font(Pango.FontDescription.from_string(DEFAULT_FONT))
        self.terminal.set_size_request(COLS * CELL_W, ROWS * CELL_H)
        # 新开终端时把焦点直接给 VTE，否则用户要先点一下才能打字。
        self.terminal.set_vexpand(True)
        self.terminal.set_hexpand(True)

        self.set_child(self.terminal)
        wire_child_exited(self.terminal, self)

        self._spawn_shell()

    # -- shell 启动 ------------------------------------------------------
    def _argv(self):
        """优先用用户的登录 shell，退回 bash。"""
        shell = os.environ.get("SHELL") or ""
        if not shell or not os.path.isabs(shell) or not os.access(shell, os.X_OK):
            shell = "/bin/bash"
        login = os.environ.get("USER") or ""
        # 用 -l 让 shell 读 profile —— 环境变量与 PATH 才和登录会话一致。
        return [shell, "-l"] if login else [shell]

    def _spawn_shell(self):
        argv = self._argv()
        envv = ["%s=%s" % (k, v) for k, v in os.environ.items()]
        try:
            self.terminal.spawn_async(
                Vte.PtyFlags.DEFAULT,
                os.path.expanduser("~"),
                argv,
                envv,
                GLib.SpawnFlags.DEFAULT,
                None, None,          # child_setup / child_setup_data
                -1,                  # timeout
                None, None,          # cancellable / callback
            )
        except GLib.Error as exc:
            # 起不来也要让用户看见原因 —— 静默空窗口是最坏的结果。
            _log("spawn %s 失败: %s" % (argv, exc.message))
            self.terminal.feed(("无法启动 %s: %s\r\n" % (argv[0], exc.message)).encode())


# --------------------------------------------------------------------------
# 应用
# --------------------------------------------------------------------------


class TerminalApp(Gtk.Application):
    def __init__(self):
        super().__init__(
            application_id=APP_ID,
            # FLAGS_NONE 而非 DEFAULT_FLAGS：两者同值 0，但 DEFAULT_FLAGS 是
            # GLib 2.74 才加的名字，在更早的 GLib 上直接 AttributeError。
            flags=Gio.ApplicationFlags.FLAGS_NONE,
        )
        self.window = None
        self._tokens = None

    def do_startup(self):
        Gtk.Application.do_startup(self)
        try:
            self._tokens = load_tokens()
            if self._tokens:
                _log("tokens: %s" % self._tokens)
        except Exception:                     # noqa: BLE001 —— 令牌不能挡住启动
            _log("tokens 加载异常（忽略）:\n%s" % traceback.format_exc())

    def do_activate(self):
        if self.window is None:
            self.window = TerminalWindow(self)
            install_actions(self, self.window)
        self.window.present()
        # present 之后把焦点交给 VTE（Gtk.ApplicationWindow 会抢走焦点）。
        self.window.terminal.grab_focus()

    def do_shutdown(self):
        self.window = None
        Gtk.Application.do_shutdown(self)


def main(argv=None):
    return TerminalApp().run(argv if argv is not None else sys.argv)


if __name__ == "__main__":
    sys.exit(main())
