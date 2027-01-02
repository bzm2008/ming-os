"""One optional, local compatibility report shared by Settings and first setup."""

import json
import os
import signal
import subprocess
import threading
import time

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk, Pango


SECTIONS = (
    ("计算与存储", (("cpu", "处理器与指令集"), ("memory", "内存"), ("disk", "磁盘"))),
    ("图形与声音", (("graphics", "显卡驱动"), ("rendering", "桌面渲染"), ("video", "视频解码"),
                   ("display", "显示输出"), ("audio", "声音播放"))),
    ("网络与连接", (("network", "无线网络"), ("ethernet", "有线网络"), ("bluetooth", "蓝牙"))),
    ("供电与睡眠", (("power", "供电"), ("sleep", "睡眠与休眠"))),
)
STATES = {"normal": "此项检查通过", "driver": "驱动已加载", "detected": "已识别",
          "limited": "受限，需检查", "unknown": "未知或未测试", "not_applicable": "不适用"}
CSS = b"""
.ming-compat-report .report-summary {
  padding: 16px; border-radius: 16px;
  background-image: linear-gradient(115deg, rgba(20,180,128,.14), rgba(36,159,220,.10));
}
.ming-compat-report .report-heading { font-size: 1.18em; font-weight: bold; }
.ming-compat-report .report-group { font-weight: bold; margin-top: 12px; }
.ming-compat-report .report-list { border-radius: 12px; border: 1px solid rgba(90,135,125,.32); }
.ming-compat-report .report-list button.flat { padding: 10px 12px; border-radius: 10px; }
.ming-compat-report .report-list button.flat:checked { background-color: rgba(33,158,144,.12); }
.ming-compat-report .report-status { font-size: .92em; }
.ming-compat-report .report-limited { font-weight: bold; }
.ming-compat-report .report-details { padding: 4px 12px 14px; }
.ming-compat-report .report-actions { padding: 8px 12px; }
"""


def _read_report(cancel):
    # Run the same offline service as the three Settings cards. Its public
    # schema only includes fixed labels, states and advice, never raw logs.
    with subprocess.Popen(["/usr/local/bin/ming-hardware-status", "report", "--json"],
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, start_new_session=True) as process:
        deadline = time.monotonic() + 12
        while not cancel.is_set() and time.monotonic() < deadline:
            try:
                data, _ = process.communicate(timeout=.20)
            except subprocess.TimeoutExpired:
                continue
            if process.returncode or len(data) > 65536:
                raise ValueError("report unavailable")
            return json.loads(data.decode("utf-8"))
        # The child owns its own process group, including any slow CLI probe.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        raise TimeoutError()


def _rows(report):
    if type(report.get("schema")) is not int or report["schema"] != 1 or type(report["virtual"]) is not bool:
        raise ValueError("unexpected report")
    sections = []
    for heading, labels in (*SECTIONS, ("软件兼容性", (("windows", "Windows 应用兼容助手"),))):
        rows = []
        for key, title in labels:
            card = report["software" if key == "windows" else "checks"][key]
            if (card["state"] not in STATES or any(
                    not isinstance(card[field], str) or not 0 < len(card[field]) <= 256
                    or not card[field].isprintable()
                    for field in ("evidence", "recommendation"))):
                raise ValueError("invalid report row")
            rows.append((key, title, card["state"], card["evidence"], card["recommendation"]))
        sections.append((heading, rows))
    return sections


def _label(text, style=None):
    label = Gtk.Label(label=text, xalign=0, wrap=True, hexpand=True)
    label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
    label.set_max_width_chars(45)
    if style:
        label.add_css_class(style)
    return label


def _box(spacing=8):
    return Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=spacing)


def _open_assistant(message):
    try:
        Gio.Subprocess.new(["/usr/local/bin/ming-compat"], Gio.SubprocessFlags.NONE)
    except GLib.Error:
        message.set_text("暂时无法打开兼容助手。请稍后从应用菜单重试。")


def _row(container, row, message, expanded):
    key, title, state, evidence, hint = row
    toggle = Gtk.ToggleButton(css_classes=["flat"])
    toggle.set_name("compat-" + key)
    header = Gtk.Box(spacing=12)
    titles = _box(2)
    titles.append(_label(title))
    titles.append(_label(STATES[state], "report-limited" if state == "limited" else "report-status"))
    header.append(titles)
    arrow = Gtk.Image.new_from_icon_name("pan-down-symbolic")
    header.append(arrow)
    toggle.set_child(header)
    toggle.update_property([Gtk.AccessibleProperty.LABEL], [title + "，" + STATES[state]])
    container.append(toggle)
    details = _box()
    details.add_css_class("report-details")
    details.append(_label(evidence))
    details.append(_label(hint))
    if key == "windows" and state == "detected":
        launch = Gtk.Button(label="打开兼容助手", halign=Gtk.Align.START)
        launch.connect("clicked", lambda _: _open_assistant(message))
        details.append(launch)
    details.set_visible(False)
    container.append(details)

    def disclose(button):
        active = button.get_active()
        (expanded.add if active else expanded.discard)(key)
        details.set_visible(active)
        arrow.set_from_icon_name("pan-up-symbolic" if active else "pan-down-symbolic")

    toggle.connect("toggled", disclose)
    toggle.set_active(key in expanded)


def build_content(dismiss):
    """One report per host. Removing the widget cancels any local probe."""
    shell = _box(0)
    shell.add_css_class("ming-compat-report")
    css = Gtk.CssProvider()
    if hasattr(css, "load_from_string"):
        css.load_from_string(CSS.decode("ascii"))
    else:
        css.load_from_data(CSS)
    scroll = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
    shell.append(scroll)
    content = _box(8)
    for side in ("start", "end", "top", "bottom"):
        getattr(content, "set_margin_" + side)(16)
    scroll.set_child(content)
    summary = _box(4)
    summary.add_css_class("report-summary")
    message = _label("正在检查本机…", "report-heading")
    summary.append(message)
    summary.append(_label("仅在本机读取状态，不联网、不上传、不修改设备。可随时关闭。"))
    content.append(summary)
    rows = _box()
    content.append(rows)

    shell.append(Gtk.Separator())
    actions = Gtk.Box(spacing=8, css_classes=["report-actions"])
    shell.append(actions)
    refresh = Gtk.Button(label="重测", tooltip_text="重新检测本机兼容性")
    copy = Gtk.Button(label="复制", tooltip_text="复制脱敏报告", sensitive=False)
    close = Gtk.Button(label="关闭", css_classes=["suggested-action"])
    actions.append(refresh)
    actions.append(copy)
    spacer = Gtk.Box(hexpand=True)
    actions.append(spacer)
    actions.append(close)
    cancel = threading.Event()
    expanded = set()
    lines = []

    def finish(result):
        if cancel.is_set():
            return GLib.SOURCE_REMOVE
        refresh.set_sensitive(True)
        if result is None:
            rows.set_visible(False)
            message.set_text("未能完成检测，请稍后重测。")
            return GLib.SOURCE_REMOVE
        rows.set_visible(True)
        virtual, sections = result
        while rows.get_first_child() is not None:
            rows.remove(rows.get_first_child())
        lines.clear()
        limited = sum(row[2] == "limited" for _, group in sections for row in group)
        overview = ("虚拟环境" if virtual else "本机检测") + (" · %d 项受限" % limited if limited else " · 逐项查看结果")
        lines.append(overview)
        message.set_text(overview)
        rows.append(_label("展开查看检测依据和建议。已识别设备或已加载驱动，仍需实际使用确认。"))
        for heading, group in sections:
            rows.append(_label(heading, "report-group"))
            lines.append("\n" + heading)
            container = _box(0)
            container.add_css_class("report-list")
            rows.append(container)
            for index, row in enumerate(group):
                if index:
                    container.append(Gtk.Separator())
                _row(container, row, message, expanded)
                _, title, state, evidence, hint = row
                lines.append("%s · %s\n%s%s" % (title, STATES[state], evidence, hint))
        copy.set_sensitive(True)
        return GLib.SOURCE_REMOVE

    def collect():
        try:
            report = _read_report(cancel)
            result = (report["virtual"], _rows(report))
        except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
            result = None
        if not cancel.is_set():
            GLib.idle_add(finish, result)

    def start(button):
        if not refresh.get_sensitive() or cancel.is_set():
            return
        if button.has_focus():
            close.grab_focus()
        refresh.set_sensitive(False)
        copy.set_sensitive(False)
        scroll.get_vadjustment().set_value(0)
        message.set_text("正在检查本机…")
        threading.Thread(target=collect, daemon=True, name="ming-compat-report").start()

    def copy_report(button):
        button.get_clipboard().set("\n".join(lines))
        message.set_text("已复制脱敏报告")
        scroll.get_vadjustment().set_value(0)

    def begin(widget):
        Gtk.StyleContext.add_provider_for_display(widget.get_display(), css,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        start(refresh)

    def release(widget):
        cancel.set()
        # The refresh callback holds the result rows. Break its signal
        # reference when the host removes this one-use report.
        refresh.disconnect(refresh_handler)
        Gtk.StyleContext.remove_provider_for_display(widget.get_display(), css)

    shell.connect("realize", begin)
    shell.connect("unrealize", release)
    close.connect("clicked", lambda _: dismiss())
    copy.connect("clicked", copy_report)
    refresh_handler = refresh.connect("clicked", start)
    return shell, close


def present(parent):
    """Present at most one native window per caller; no probe until requested."""
    previous = getattr(parent, "_ming_compat_report", None)
    if previous is not None:
        previous.present()
        return previous
    width = min(660, max(320, (parent.get_width() or 720) - 32))
    height = min(640, max(300, (parent.get_height() or 680) - 32))
    win = Gtk.Window(title="兼容性报告", transient_for=parent, modal=True,
                     destroy_with_parent=True, default_width=width, default_height=height)
    shell, _ = build_content(win.close)
    win.set_child(shell)

    def release(window):
        if getattr(parent, "_ming_compat_report", None) is window:
            parent._ming_compat_report = None
        return False

    def key_pressed(_controller, key, *_args):
        if key == Gdk.KEY_Escape:
            win.close()
            return True
        return False

    keys = Gtk.EventControllerKey()
    keys.connect("key-pressed", key_pressed)
    win.add_controller(keys)
    win.connect("close-request", release)
    win.connect("unrealize", release)
    parent._ming_compat_report = win
    win.present()
    return win
