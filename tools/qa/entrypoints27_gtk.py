"""Native GTK4 and GIO test. Requires a private Xvfb and disposable D-Bus session.

xvfb-run -a -s "-screen 0 1024x768x24" dbus-run-session -- \
  python3 -IB tools/qa/entrypoints27_gtk.py --output /tmp/entrypoint-test

For a disposable installed VM, copy this file and entrypoints27.py together and
add --installed. Only a synthetic .desktop entry is executed. Installed apps
are checked for metadata, theme lookup and searchability, not product startup.
"""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import Mock


KEY = "org.example.MingCatalogTest"
TITLE = "青岚联测"
TERM = "受控测试关键词"


def private_display():
    display = os.environ.get("DISPLAY", "").split(".")[0]
    if not re.fullmatch(r":[0-9]+", display):
        return False
    for task in Path("/proc").glob("[0-9]*"):
        try:
            if ((task / "comm").read_text().strip() == "Xvfb"
                    and display.encode() in (task / "cmdline").read_bytes().split(b"\0")):
                return True
        except OSError:
            pass
    return False


def exercise(home, installed, output):
    here = Path(__file__).resolve().parent
    if installed:
        shell, search = Path("/usr/lib/ming-os"), Path("/usr/local/lib/ming-os/ming-search")
    else:
        repo = here.parent.parent
        shell, search = repo / "desktop/shell", repo / "apps/ming-search"
    sys.path[:0] = [str(here), str(shell), str(search)]
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Gdk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gio, GLib, Gdk, Gtk
    from ming_shell import catalog27, desktop, launcher_model, menus27, notify_model, shell_model, taskbar27
    from entrypoints27 import APPLICATIONS, HELPERS

    Adw.init()
    spec = importlib.util.spec_from_file_location("ming_search_test_ui", search / "main.py")
    ui = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ui)
    assert ui.CATALOG is catalog27
    app = Adw.Application(flags=Gio.ApplicationFlags.NON_UNIQUE)
    assert app.register(None)
    app.shell_state = shell_model.ShellState()
    app.notifications = SimpleNamespace(model=notify_model.NotificationModel())
    app.shell_service = None
    app.apply_show_launcher = lambda: app.launcher.show()
    app.apply_toggle_launcher = lambda: app.launcher.toggle()
    app.apply_show_desktop = Mock()
    if not installed:
        desktop.WALLPAPER = str(repo / "desktop/design/wallpapers/terrace.png")

    def pump(ms=240):
        loop = GLib.MainLoop()
        GLib.timeout_add(ms, loop.quit)
        loop.run()

    def wait_for(what, condition):
        end = time.monotonic() + 7
        while not condition():
            if time.monotonic() > end:
                raise AssertionError("Timed out: " + what)
            pump(35)

    def capture(name):
        pump()
        if output:
            path = str(output / (name + ".png"))
            command = ["import", "-window", "root", path] if shutil.which("import") else ["scrot", path]
            subprocess.run(command, check=True, timeout=10)

    # No personal files, power actions, hardware probes or external services.
    data = home / "data"
    directory = data / "applications"
    directory.mkdir(parents=True)
    if not installed:
        for name in ("ming-files", "ming-browser", "ming-store", "ming-tea", "papyrus-workbench",
                     "ming-photos", "ming-terminal", "ming-settings", "ming-music", "ming-recorder"):
            (directory / (name + ".desktop")).write_text(
                "[Desktop Entry]\nName=" + name + "\nType=Application\nIcon=folder\nExec=/usr/bin/false\n")
    file = data / "flatpak/exports/share/applications" / (KEY + ".desktop")
    run = home / "record.py"
    run.write_text('''import sys
from pathlib import Path
with Path(__file__).with_suffix(".log").open("a") as trace:
    trace.write(sys.argv[1] + "\\n")
''')
    marker = run.with_suffix(".log")

    def install(version):
        file.parent.mkdir(parents=True, exist_ok=True)
        staged = file.with_suffix(".new")
        staged.write_text(
            "[Desktop Entry]\nType=Application\nName=Test app %s\nName[zh_CN]=%s%s超长中文应用名称与键盘操作\n"
            'Exec=/usr/bin/python3 -IB "%s" %s %%U\nTryExec=/usr/bin/python3\n'
            "Keywords[zh_CN]=%s;\nIcon=folder\nCategories=Office;\nTerminal=false\n" %
            (version, TITLE, version, run, version, TERM))
        staged.replace(file)

    def launches():
        return marker.read_text().splitlines() if marker.exists() else []

    def press(key, name):
        if shutil.which("xdotool"):
            subprocess.run(["xdotool", "key", "--clearmodifiers", name], check=True, timeout=4)
        else:
            assert menu._navigate(None, key, 0, Gdk.ModifierType.CONTROL_MASK)
        pump()

    report = {"installed": installed, "keyboard": "xdotool" if shutil.which("xdotool") else "controller",
              "layouts": [], "installed_apps": [], "launch_target": "synthetic-only"}
    ui.style()
    bar = app.dock = taskbar27.Taskbar(app, None, {})
    menu = app.launcher = menus27.StartMenu(application=app)
    bar.status._probe = Mock()
    bar.status.collector.dispatch = Mock()
    bar.status.collector.probe_session = Mock()
    window = None
    try:
        assert bar.present() and menu.build()
        grid = bar.desktop.grid
        assert grid and len(grid.layout.tiles) == 4
        names = {Path(entry.desktop_file).stem for entry in bar._entries}
        assert not names.intersection(HELPERS)
        if installed:
            theme = Gtk.IconTheme.get_for_display(Gdk.Display.get_default())
            assert set(APPLICATIONS) <= names, sorted(set(APPLICATIONS) - names)
            for name in APPLICATIONS:
                item = grid.catalog[launcher_model.derive_app_id(name)]
                assert item.icon == name and theme.has_icon(name), name
                art = theme.lookup_icon(name, [], 48, 1, Gtk.TextDirection.LTR, Gtk.IconLookupFlags.FORCE_REGULAR)
                assert art and art.get_file() and art.get_file().get_path(), name
                assert Gio.DesktopAppInfo.new_from_filename(item.desktop_file), name
                report["installed_apps"].append([name, item.category])
        assert menu.show()
        pump()
        report["screen"] = list(bar.monitor)
        menu.apps_link.emit("clicked")
        assert menu.all_apps and menu.category.get_visible()
        press(Gdk.KEY_2, "ctrl+2")
        assert menu.category.get_selected() == 1
        assert KEY not in grid.catalog
        install("1")
        wait_for("first Flatpak export", lambda: KEY in grid.catalog and any(x.app_id == KEY for x in menu.apps))
        assert all(x.category == "办公学习" for x in menu.apps)
        # One query must find the same launchable app even if a different category is selected.
        press(Gdk.KEY_3, "ctrl+3")
        assert menu.category.get_selected() == 2 and all(x.app_id != KEY for x in menu.apps)
        menu.search_entry.set_text(TERM)
        wait_for("localized keyword", lambda: menu.selected_app and menu.selected_app.app_id == KEY)
        selected = menu.selected_app
        menu._manage(selected, "pin")
        assert KEY in dict(bar._pinned)
        press(Gdk.KEY_d, "ctrl+d")
        assert not menu.visible and grid.layout.containing(KEY) and KEY in grid.icons
        assert len(grid.layout.tiles) == 5
        assert menu.show()
        pump()
        assert menu.selected_app.app_id == KEY
        menu._rows[menu.selected_index].emit("clicked")
        wait_for("native menu launch", lambda: not menu.visible and launches() == ["1"])

        window = ui.SearchWindow(app, ui.Desktop())
        window.tabs["应用"].set_active(True)
        window.entry.set_text(TERM)
        window.present()
        wait_for("global search load", lambda: window.hits and window.hits[0].target == file.name)
        if installed:
            for name in APPLICATIONS:
                if name != "ming-search":
                    assert name + ".desktop" in window.desktop.infos, name
        assert "文件" not in window.status.get_label()
        stale = window.hits[0]
        install("2")
        assert not window.desktop.open(stale)
        wait_for("changed name in both windows", lambda: window.hits and TITLE + "2" in window.hits[0].title
                 and TITLE + "2" in grid.title(KEY))
        assert "文件" not in window.status.get_label()
        capture("global-search")
        window.results.emit("row-activated", window.results.get_row_at_index(0))
        wait_for("global search launch", lambda: window.closed and launches() == ["1", "2"])
        grid.icons[KEY].emit("clicked")
        wait_for("desktop launch", lambda: launches() == ["1", "2", "2"])
        # The taskbar item may be folded at low widths. Use its normal click path.
        def item():
            return next(i for group in bar._items for i in (group.folded if group.overflow else [group])
                        if i.key == KEY)

        bar._on_item_clicked(None, item())
        wait_for("taskbar launch", lambda: launches() == ["1", "2", "2", "2"])
        assert menu.show()
        pump()
        menu.search_entry.set_text("")
        wait_for("clear the query", lambda: not menu.query)
        press(Gdk.KEY_2, "ctrl+2")
        for mode, factor, theme in (("split", 1, "light"), ("classic", 2, "dark"), ("unified", 2, "light")):
            bar.text_factor = factor
            bar.apply_preferences({"dock": {"layout": mode}, "appearance": {"theme": theme},
                                   "care": {"enabled": mode == "unified", "contrast": "high"}})
            pump()
            assert bar.plan.mode == mode and bar.plan.text_scale == factor
            assert menu.panel.get_width() <= bar.monitor[2] and menu.category.get_mapped()
            assert menu.panel.get_height() + menu.panel.get_margin_bottom() <= bar.monitor[3]
            assert KEY in dict(bar._pinned) and any(x.app_id == KEY for x in menu.apps)
            assert menu.category.get_selected() == 1
            capture("category-%s-%s-%d" % (mode, theme, factor * 100))
            report["layouts"].append([mode, theme, factor, menu.panel.get_width(), menu.panel.get_height()])
        menu.search_entry.set_text(TERM)
        wait_for("new version in menu", lambda: menu.selected_app and TITLE + "2" in menu.selected_app.name)
        file.unlink()
        assert not menu.activate_selected()
        wait_for("uninstall refresh", lambda: not menu.apps and KEY not in grid.catalog and item().invalid)
        assert menu.visible and menu.empty_label.get_mapped()
        grid.launch(KEY)
        assert grid.layout.containing(KEY)
        capture("uninstalled")
        install("3")
        wait_for("reinstall recovers pins", lambda: KEY in grid.catalog and menu.selected_app
                 and TITLE + "3" in menu.selected_app.name and not item().invalid)
        assert grid.layout.containing(KEY) and KEY in dict(bar._pinned)
        assert launches() == ["1", "2", "2", "2"] and not bar.status.collector.dispatch.called
        report.update(launches=launches(), stale_rejected=True, removed_rejected=True,
                      refresh=["add", "update", "uninstall", "reinstall"], passed=True)
        return report
    finally:
        if window and not window.closed:
            window.close()
        menu.stop()
        bar.stop()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--installed", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if not __debug__ or not private_display() or not os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        raise SystemExit("Requires private Xvfb and dbus-run-session, with assertions enabled")
    if args.output:
        args.output.mkdir(parents=True, exist_ok=True)
        if any(args.output.iterdir()):
            raise SystemExit("Use a new or empty output directory")
    with tempfile.TemporaryDirectory(prefix="ming-entrypoints-") as tmp:
        os.environ.update(HOME=tmp, XDG_CONFIG_HOME=tmp + "/config", XDG_DATA_HOME=tmp + "/data",
                          XDG_DATA_DIRS="/usr/local/share:/usr/share", XDG_CACHE_HOME=tmp + "/cache",
                          XDG_STATE_HOME=tmp + "/state", XDG_CURRENT_DESKTOP="Ming", GTK_A11Y="none",
                          MING_SESSION_DISABLE_POWER_SYSCALL="1", GDK_BACKEND="x11",
                          GSK_RENDERER="cairo", GSETTINGS_BACKEND="memory")
        result = exercise(Path(tmp), args.installed, args.output)
        rendered = json.dumps(result, indent=2, ensure_ascii=False)
        if args.output:
            (args.output / "entrypoints.json").write_text(rendered + "\n")
        print(rendered)
