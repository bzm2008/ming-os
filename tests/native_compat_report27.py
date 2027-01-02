#!/usr/bin/env python3
"""Offline GTK4 contract. Run with GDK_BACKEND=x11 xvfb-run -a dbus-run-session -- python3 tests/native_compat_report27.py."""
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import threading
import time

import gi
gi.require_version("Gtk", "4.0")
from gi.repository import Gio, GLib, Gtk


ASSETS = Path(__file__).resolve().parents[1]/"assets"
sys.path.insert(0, str(ASSETS))
import ming_compat_report27 as ui


def fixture():
    hardware = runpy.run_path(str(ASSETS/"ming-hardware-status.py"))
    data = {
        "lspci": "00:01.0 VGA compatible controller: Test\n\tKernel driver in use: virtio-pci",
        "glxinfo": "OpenGL renderer string: llvmpipe",
        "systemd-detect-virt": "",
        "lscpu": "Architecture: x86_64\nFlags: sse2",
        "cat /proc/meminfo": "MemTotal: 1987654 kB",
        "cat /sys/power/state": "freeze mem",
        "lsblk": "disk",
        "nmcli": "test:ethernet:connected",
        "aplay": "card 0: Test Audio, device 0: Test",
        "xrandr": "VIRTUAL connected 1024x768+0+0",
        "test": "",
    }

    def fake(command, timeout):
        key = " ".join(command) if command[0] == "cat" else command[0]
        return (0, data[key], "") if key in data else (1, "", "")

    result = hardware["HardwareStatus"](runner=fake, render_nodes=lambda: []).report()
    result["checks"]["cpu"]["recommendation"] = "中文长标签和应用兼容性说明应正常换行，不能遮挡证据或按键。" * 3
    return result


def wait(predicate, timeout=4):
    stop = time.monotonic() + timeout
    while time.monotonic() < stop:
        GLib.MainContext.default().iteration(False)
        if predicate():
            return
        time.sleep(.005)
    raise AssertionError("compatibility UI did not reach expected state")


def settle():
    until = time.monotonic() + .28
    wait(lambda: time.monotonic() >= until)


def children(widget):
    item = widget.get_first_child()
    while item is not None:
        yield item
        yield from children(item)
        item = item.get_next_sibling()


def capture(suffix):
    folder = os.environ.get("MING_UI_EVIDENCE_DIR")
    if folder:
        out = Path(folder)
        out.mkdir(parents=True, exist_ok=True)
        subprocess.run(["import", "-window", "root", str(out/("compatibility-" + suffix + ".png"))],
                       timeout=8, check=True)


def test_window(width, font, suffix):
    # Only this process changes its own GtkSettings. No system preferences.
    Gtk.Settings.get_default().set_property("gtk-font-name", "Sans " + str(font))
    parent = Gtk.Window(title="Mock host", default_width=width+32, default_height=640)
    parent.present()
    wait(lambda: parent.get_width() > 0)
    response = fixture()
    invoked = []
    paused, stopped = threading.Event(), threading.Event()

    def read(cancel):
        invoked.append(1)
        if len(invoked) == 2:
            raise TimeoutError("private diagnostic must not appear")
        if len(invoked) == 4:
            paused.set()
            if cancel.wait(3):
                stopped.set()
        return response

    ui._read_report = read
    win = ui.present(parent)
    assert ui.present(parent) is win

    def button(label):
        return next(item for item in children(win.get_child())
                    if isinstance(item, Gtk.Button) and item.get_label() == label)

    def cpu():
        return next(item for item in children(win.get_child()) if item.get_name() == "compat-cpu")

    def rows():
        return [w for w in children(win.get_child()) if isinstance(w, Gtk.ToggleButton)]

    refresh, copy = button("重测"), button("复制")
    wait(lambda: refresh.get_sensitive() and copy.get_sensitive() and len(rows()) == 14)
    assert len(invoked) == 1
    assert cpu().grab_focus()
    cpu().activate()
    wait(lambda: cpu().get_active())
    settle()
    scroll = win.get_child().get_first_child()
    scroll.get_vadjustment().set_value(0)
    settle()
    assert win.get_width() <= width + 8
    assert win.get_height() <= 640
    assert all(item.get_width() > 0 for item in (refresh, copy, button("关闭")))
    assert cpu().get_next_sibling().get_visible()
    visible = [widget for widget in children(win.get_child())
               if isinstance(widget, Gtk.Label) and widget.get_mapped()]
    assert any("中文长标签" in w.get_text() for w in visible)
    for label in visible:
        text_width, text_height = label.get_layout().get_pixel_size()
        assert text_width <= label.get_width() + 3, (label.get_text(), text_width, label.get_width())
        assert text_height <= label.get_height() + 3, (label.get_text(), text_height, label.get_height())
    capture(suffix)

    refresh.emit("clicked")
    wait(lambda: refresh.get_sensitive() and not copy.get_sensitive())
    assert all("private diagnostic" not in w.get_text() for w in visible)
    refresh.emit("clicked")
    wait(lambda: refresh.get_sensitive() and copy.get_sensitive())
    assert len(rows()) == 14 and cpu().get_active()
    refresh.emit("clicked")
    wait(paused.is_set)
    button("关闭").emit("clicked")
    wait(lambda: stopped.is_set() and not win.get_visible())
    assert parent._ming_compat_report is None
    assert len(invoked) == 4
    reopened = ui.present(parent)
    assert reopened is not win
    wait(lambda: len(invoked) == 5 and sum(isinstance(item, Gtk.ToggleButton)
                                         for item in children(reopened.get_child())) == 14)
    reopened.close()
    wait(lambda: parent._ming_compat_report is None)
    parent.close()
    settle()


def test_first_setup(home):
    """The real fullscreen host, with synthetic data and a private progress file."""
    sys.path.insert(0, str(ASSETS.parent / "desktop/oobe"))
    import ming_oobe as welcome
    from oobe_model import STEP_STORAGE, progress_page, progress_reset

    settings, progress = home/"settings.json", home/"progress.json"
    assert welcome.save_settings({"appearance": {"theme": "dark"},
                                  "dock": {"layout": "classic", "pinned": ["files"]}}, settings)
    assert welcome.save_progress(progress_page(progress_reset(), STEP_STORAGE, True), progress)
    errors = []
    response = fixture()
    probes = []

    def read(cancel):
        probes.append(cancel)
        if len(probes) == 1:
            raise TimeoutError("private diagnostic")
        return response

    def button(parent, caption):
        return next(w for w in children(parent) if isinstance(w, Gtk.Button) and w.get_label() == caption)

    def key(*names):
        subprocess.run(["xdotool", "key", *names], timeout=5, check=True)
        settle()

    def exercise(host):
        wait(lambda: host.get_mapped() and host.get_width() > 0)
        subprocess.run(["xdotool", "search", "--onlyvisible", "--name", "^欢迎使用 Ming OS$",
                        "windowfocus"], timeout=5, check=True)
        wait(host.is_active)
        opener = button(host, "查看本机兼容性")
        before = settings.read_bytes(), progress.read_bytes()
        title_height = []
        for factor in (1, 2):
            Gtk.Settings.get_default().set_property("gtk-xft-dpi", 96*1024*factor)
            assert opener.grab_focus()
            key("space")
            wait(lambda: host._report is not None)
            shade, _ = host._report
            panel = shade.get_first_child()
            close, copy, refresh = (button(panel, title) for title in ("关闭", "复制", "重测"))
            wait(refresh.get_sensitive)
            assert host.get_focus() == close and not opener.is_sensitive()
            assert host.get_default_widget() is None
            assert not host._next_button.grab_focus()
            if factor == 1:
                assert not copy.get_sensitive()
                assert any("未能完成检测" in w.get_text() for w in children(panel) if isinstance(w, Gtk.Label))
                refresh.emit("clicked")
            wait(copy.get_sensitive)
            key("alt+s", "alt+Left", "Tab")
            assert host.get_focus().is_ancestor(panel)
            cpu = next(w for w in children(panel) if w.get_name() == "compat-cpu")
            assert cpu.grab_focus()
            key("space")
            wait(cpu.get_active)
            settle()
            ok, rect = panel.compute_bounds(host)
            assert ok and rect.get_x() >= 15 and rect.get_y() >= 15
            assert abs(rect.get_x()*2 + rect.get_width() - host.get_width()) <= 1
            assert abs(rect.get_y()*2 + rect.get_height() - host.get_height()) <= 1
            assert (shade.get_width(), shade.get_height()) == (host.get_width(), host.get_height())
            assert host.pick(8, 8, Gtk.PickFlags.DEFAULT) == shade
            ok, behind = host._next_button.compute_bounds(host)
            assert ok
            hit = host.pick(behind.get_x() + behind.get_width()/2,
                            behind.get_y() + behind.get_height()/2, Gtk.PickFlags.DEFAULT)
            assert hit == shade or hit.is_ancestor(panel)
            title_height.append(panel.get_first_child().get_layout().get_pixel_size()[1])
            long_text = next(w for w in children(panel) if isinstance(w, Gtk.Label)
                             and "中文长标签" in w.get_text())
            w, h = long_text.get_layout().get_pixel_size()
            assert long_text.get_mapped() and w <= long_text.get_width()+3 and h <= long_text.get_height()+3
            capture("setup-%d" % (factor*100))
            copy.emit("clicked")
            texts = []
            copy.get_clipboard().read_text_async(None, lambda cb, res: texts.append(cb.read_text_finish(res)))
            wait(lambda: bool(texts))
            assert "中文长标签" in texts[0] and "private diagnostic" not in texts[0]
            if factor == 1:
                key("Escape")
            else:
                close.emit("clicked")
            wait(lambda: probes[-1].is_set() and host._report is None)
            assert host.get_focus() == opener and host.get_default_widget() == host._next_button
            assert host.step == STEP_STORAGE and host.shortcut
            assert before == (settings.read_bytes(), progress.read_bytes())
        assert title_height[1] >= 1.8 * title_height[0], title_height
        assert len(probes) == 3

    def check():
        app = Gio.Application.get_default()
        if getattr(app, "window", None) is None:
            return GLib.SOURCE_CONTINUE
        try:
            exercise(app.window)
        except BaseException as exc:
            errors.append(exc)
        finally:
            app.quit()
        return GLib.SOURCE_REMOVE

    ui._read_report = read
    Gtk.Settings.get_default().set_property("gtk-font-name", "Sans 11")
    GLib.idle_add(check)
    assert welcome.run_gui(settings, progress, app_id="os.ming.ReportTest") == 0
    if errors:
        raise errors[0]
    assert len(probes) == 3


if __name__ == "__main__":
    assert __debug__ and sys.platform == "linux" and os.environ.get("GDK_BACKEND") == "x11"
    Gtk.init()
    test_window(640, 11, "standard")
    test_window(360, 22, "narrow-large")
    with tempfile.TemporaryDirectory(prefix="ming-report-") as directory:
        test_first_setup(Path(directory))
    print("compatibility report: standard, narrow, OOBE 100/200%, focus, copy, timeout, retry and cancel passed")
