"""Offline Xvfb smoke test for live GTK surface changes.

dbus-run-session -- xvfb-run -a -s "-screen 0 1280x800x24" env GSK_RENDERER=cairo \
    MING_UI_EVIDENCE_DIR=/tmp/ming-jade-ui python3 -B desktop/shell/tests/jade27.py
"""
import json
import os
from pathlib import Path
import re
import resource
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import Mock


def isolated_display():
    """Never capture a real X11 session. Require a local Xvfb server."""
    display = os.environ.get("DISPLAY", "").split(".")[0]
    if not re.fullmatch(r":[0-9]+", display):
        return False
    for task in Path("/proc").glob("[0-9]*"):
        try:
            if (task / "comm").read_text().strip() == "Xvfb" and (
                    display.encode() in (task / "cmdline").read_bytes().split(b"\0")):
                return True
        except OSError:
            continue
    return False


def exercise(home):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from native27 import Gtk, Gio, StartMenu, taskbar27, bounds, capture, check_dock, pump
    from ming_shell import desktop, jade27, notify_model, shell_model

    Gtk.init()
    app = Gtk.Application(flags=Gio.ApplicationFlags.NON_UNIQUE)
    assert app.register(None)
    app.shell_state = shell_model.ShellState()
    app.notifications = SimpleNamespace(model=notify_model.NotificationModel())
    app.shell_service = None
    app.apply_show_launcher = lambda: app.launcher.show()
    app.apply_toggle_launcher = lambda: app.launcher.toggle()
    app.apply_show_desktop = Mock()
    desktop.WALLPAPER = str(Path(__file__).resolve().parents[2] / "design/wallpapers/terrace.png")
    # Only index synthetic menu entries. Never invoke applications or hardware controls.
    folder = home / "data/applications"
    folder.mkdir(parents=True)
    for (_, (stem, *_)), name in zip(taskbar27.APPS, (
            "Ming 文件", "若蘅浏览器", "应用商店", "铭荼", "Papyrus", "照片", "铭录", "终端", "设置中心")):
        (folder / (stem + ".desktop")).write_text(
            f"[Desktop Entry]\nName={name}\nType=Application\nIcon={stem}\nExec=/usr/bin/true\n")

    errors = []
    validator = Gtk.CssProvider()
    validator.connect("parsing-error", lambda _, section, error: errors.append(str(error)))
    for night in (False, True):
        for mode in ("full", "lite", "solid"):
            css = jade27.shell_css(night, 94, False, mode=mode)
            if hasattr(validator, "load_from_string"):
                validator.load_from_string(css)
            else:
                validator.load_from_data(css.encode())
            assert not errors, (mode, errors)

    bar = app.dock = taskbar27.Taskbar(app, None, {})
    menu = app.launcher = StartMenu(application=app)
    bar.status._probe = Mock()
    bar.status.collector.dispatch = Mock()
    bar.status.collector.probe_session = Mock()
    result = {"requested_auto": bar.glass_mode, "samples": []}
    try:
        assert bar.present() and menu.build()
        pump()
        check_dock(bar)
        original = (bar.plan, bar._windows, tuple(bar._pinned))
        for theme in ("light", "dark"):
            for mode in ("full", "lite", "solid"):
                tag = f"jade-{theme}-{mode}"
                start = time.perf_counter()
                bar.apply_preferences({"appearance": {"glass": mode, "theme": theme}})
                elapsed = round(1000 * (time.perf_counter() - start), 3)
                assert bar.glass_mode == mode and bar.night == (theme == "dark")
                assert menu.show()
                capture(tag + "-menu")
                check_dock(bar)
                assert menu.panel.get_mapped() and menu._rows
                assert menu.window.get_focus() in (menu.search_entry, menu.search_entry.get_delegate())
                search = bounds(menu.search_entry, menu.panel)
                assert search[2] > 100 and search[3] >= 44 and menu.panel.get_opacity() == 1
                assert menu.hide()
                bar.status.open_center()
                capture(tag + "-center")
                assert bar.status.center.get_mapped()
                assert all(bar.status.tiles[key].get_mapped() for key in bar.status.chosen)
                bar.status.center.popdown()
                pump()
                assert original == (bar.plan, bar._windows, tuple(bar._pinned))
                result["samples"].append(dict(theme=theme, mode=mode, search=search,
                                              css_apply_ms=elapsed, dock=bar.plan.rectangles))
        # Change the rendering policy only, then recover the same user slider.
        custom = {"dock": {"opacity": 47}, "appearance": {"glass": "full"}}
        bar.apply_preferences(custom)
        bar.apply_preferences({**custom, "appearance.transparency": False})
        assert bar.glass_mode == "solid" and bar.preferences["opacity"] == 47
        bar.apply_preferences(custom)
        assert bar.glass_mode == "full" and bar.preferences["opacity"] == 47
        assert not bar.status.collector.dispatch.called
        assert not (home / "config/ming/settings.json").exists()
        result["peak_rss_kib"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        result["passed"] = True
        print(json.dumps(result))
        if os.environ.get("MING_UI_EVIDENCE_DIR"):
            path = Path(os.environ["MING_UI_EVIDENCE_DIR"]) / "jade27.json"
            path.write_text(json.dumps(result, indent=2) + "\n")
    finally:
        menu.stop()
        bar.stop()


if __name__ == "__main__":
    if not __debug__ or not isolated_display():
        raise SystemExit("Requires a private Xvfb display and enabled assertions")
    with tempfile.TemporaryDirectory(prefix="ming-jade-") as directory:
        os.environ.update(HOME=directory, XDG_CONFIG_HOME=directory + "/config",
                          XDG_CACHE_HOME=directory + "/cache", XDG_STATE_HOME=directory + "/state",
                          XDG_DATA_HOME=directory + "/data", MING_SESSION_DISABLE_POWER_SYSCALL="1",
                          GTK_A11Y="none", GDK_BACKEND="x11", GSETTINGS_BACKEND="memory")
        exercise(Path(directory))
