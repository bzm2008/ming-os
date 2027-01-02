#!/usr/bin/env python3
"""Debian 13 + isolated Xvfb + ming-wm. See native27.py for screenshot settings.

MING_DISPOSABLE_X11=1 GSK_RENDERER=cairo python3 desktop/shell/tests/desktop_grid27.py
"""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import Mock

from native27 import GLib, Gio, Gtk, StartMenu, capture, check_dock, notify_model, taskbar27
from ming_shell import desktop_grid as model, dock_model, launcher_model


def pump(ms=170):
    loop = GLib.MainLoop()
    GLib.timeout_add(ms, loop.quit)
    loop.run()


def send(*args):
    subprocess.run(["xdotool", *map(str, args)], check=True, timeout=4)
    pump()


def center(widget, root):
    ok, box = widget.compute_bounds(root)
    assert ok and box.get_width() > 0 and box.get_height() > 0
    return (int(box.get_x() + box.get_width() / 2), int(box.get_y() + box.get_height() / 2))


def drag(start, end, check=None):
    x, y = start
    send("mousemove", x, y, "mousedown", 1)
    try:
        send("mousemove", x + 24, y + 14)
        send("mousemove", end[0] + 5, end[1] + 5)
        send("mousemove", *end)
        if check:
            pump(model.HOVER_MS + 180)
            check()
    finally:
        send("mouseup", 1)
    pump(360)


def exercise(bar, menu):
    grid = bar.desktop.grid
    layout = grid.layout
    defaults = [tile.apps[0] for tile in layout.tiles]
    assert len(defaults) == 4
    capture("desktop-grid")
    check_dock(bar)
    # 本地测试条目模拟超额运行项，不启动程序，不改实际固定列表。
    original_items = list(bar._items)
    extra = [dock_model.DockItem(f"qa-{i}", name=f"窗口 {i}", running=True, count=i + 1,
                                 icon="accessories-text-editor") for i in range(14)]
    crowded = original_items[:-1] + extra + original_items[-1:]
    bar._render(crowded)
    capture("desktop-dock-overflow-fixture")
    check_dock(bar)
    assert len(bar._items) == bar.plan.capacity and bar._items[-1].overflow
    assert bar._items[:-1] + bar._items[-1].folded == crowded
    bar.refresh()
    pump()
    browser = grid.icons[defaults[1]]
    label = browser.get_child().get_last_child()
    assert label.get_text() == "若蘅浏览器" and not label.get_layout().is_ellipsized()
    assert browser.get_width() == model.TILE_WIDTH, browser.get_width()
    clicks = [(74, 65), (74, 165), (74, 262), (74, 390)]
    for key, pos in zip(defaults, clicks):
        assert grid._at(*pos) == key, (key, pos, grid._at(*pos))
        send("mousemove", *pos, "click", 1)
    assert [call.args[0] for call in bar.open_app.call_args_list] == ["files", "world", "store", "tea"]

    assert menu.show()
    send("mousemove", bar.monitor[2] - 2, 20)
    capture("desktop-grid-menu")
    fixed = [center(widget, menu.window) for widget in (menu.search_entry, menu.footer)]
    catalog = menu._catalog
    menu._catalog = catalog + [launcher_model.LauncherApp(
        app_id=f"qa-{i}", name=f"测试应用长标题{i}", exec_argv=["true"]) for i in range(42)]
    menu.apps_link.emit("clicked")
    pump()
    menu._select(len(menu._rows) - 1)
    pump()
    assert menu.viewport.get_vadjustment().get_value() > 0
    assert fixed == [center(widget, menu.window) for widget in (menu.search_entry, menu.footer)]
    capture("desktop-grid-scroll-fixture")
    menu._catalog = catalog
    menu.apps_link.emit("clicked")
    menu.search_entry.set_text("Papyrus")
    pump(520)
    index = next(i for i, app in enumerate(menu.apps) if app.name == "Papyrus")
    key = menu.apps[index].app_id
    drag(center(menu._rows[index], menu.window), (186, 65))
    assert not menu.visible and layout.containing(key), ("launcher drag", menu.visible, layout.tiles)
    assert grid._at(186, 65) == key
    menu._launcher.assert_not_called()

    def preview():
        assert grid.preview and not layout.containing(key).folder, ("preview", grid.drag, grid.hover)
        capture("desktop-group-preview")

    drag((186, 65), clicks[0], preview)
    assert layout.at(0).apps == (defaults[0], key), layout.tiles
    send("mousemove", *clicks[0], "click", 1)
    assert grid.folder and len(grid.members) == 2
    send("key", "F2")
    assert grid.editor
    grid.editor.set_text("文档与办公")
    send("key", "Return")
    assert layout.at(0).name == "文档与办公"
    capture("desktop-folder")
    send("key", "Escape")
    assert not grid.folder
    persisted = model.Layout(path=layout.path)
    assert persisted.tiles == layout.tiles and not persisted.read_only
    send("mousemove", *clicks[0], "click", 1)
    drag(center(grid.members[key], grid.stage), (186, 65))
    assert not grid.folder and layout.at(0).apps == (defaults[0],) and grid._at(186, 65) == key
    send("key", "ctrl+z")
    assert layout.at(0).name == "文档与办公"

    def selection():
        assert grid.selected == set(defaults[1:]), grid.selected
        capture("desktop-selection")

    drag((148, 465), (8, 132), selection)
    send("key", "ctrl+g")
    assert layout.at(1).apps == tuple(defaults[1:])
    send("key", "ctrl+z")
    assert layout.at(1).apps == (defaults[1],)
    send("mousemove", *clicks[0], "click", 3)
    capture("desktop-folder-menu")
    send("key", "Escape")

    # Populate an additional page from the same XDG registry, then use real keys.
    extra = [app for app in grid.catalog if not layout.containing(app)][:8]
    assert len(extra) == 8
    assert layout.group(extra, layout.at(0))
    grid.render()
    pump()
    send("mousemove", *clicks[0], "click", 1)
    assert grid.folder and len(grid.members) == 9
    capture("desktop-folder-page1")
    send("key", "Page_Down")
    assert grid.folder_page == 1 and list(grid.members) == extra[-1:]
    capture("desktop-folder-page2")
    footer = grid.card.get_last_child()
    send("mousemove", *center(footer.get_last_child(), grid.stage), "click", 1)
    assert not grid.folder and all(not tile.folder for tile in layout.tiles)
    send("key", "ctrl+z")
    assert layout.at(0).name == "文档与办公" and len(layout.at(0).apps) == 10
    assert model.Layout(path=layout.path).tiles == layout.tiles
    print("desktop grid OK", bar.monitor, len(layout.tiles), "tiles", flush=True)


def main(root):
    os.environ.update(XDG_CONFIG_HOME=str(root / "config"), XDG_DATA_HOME=str(root))
    registry = root / "applications"
    registry.mkdir()
    for stem, name in (("ming-files", "文件"), ("ming-browser", "若蘅浏览器"),
                       ("ming-store", "应用商店"), ("ming-assistant", "铭荼"),
                       ("papyrus-workbench", "Papyrus"), ("ming-photos", "铭览"),
                       ("ming-recorder", "铭录"), ("ming-terminal", "终端"),
                       ("ming-settings", "设置"), ("qa-calendar", "日历"),
                       ("qa-pdf", "阅读器"), ("qa-calc", "计算器"), ("qa-notes", "便签")):
        (registry / (stem + ".desktop")).write_text(
            f"[Desktop Entry]\nType=Application\nName={name}\nExec=/usr/bin/true\nIcon=accessories-text-editor\n")
    original = {p: p.read_bytes() for p in registry.iterdir()}
    # Exercise editing a pre-existing four-icon user layout. New-install
    # default composition and migration preservation have dedicated tests.
    model._write(root/"config/ming/desktop-grid.json", [
        model.Tile(i,(launcher_model.derive_app_id(stem),)) for i,stem in enumerate(
            ("ming-files","ming-browser","ming-store","ming-assistant"))])
    # Release every X connection from the first process before the new
    # desktop is mapped. A stopped GTK loop can still own an X surface.
    subprocess.run([sys.executable, __file__, "--first"], check=True, timeout=60)
    # Exercise a fresh process and the real catalog lookup, not just JSON parsing.
    subprocess.run([sys.executable, __file__, "--reopen"], check=True, timeout=25)
    assert original == {p: p.read_bytes() for p in registry.iterdir()}


def session(reopen=False):
    Gtk.init()
    app = Gtk.Application(flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.register(None)
    app.notifications = SimpleNamespace(model=notify_model.NotificationModel())
    app.shell_service = None
    app.apply_toggle_launcher = lambda: app.launcher.toggle()
    app.apply_show_launcher = lambda: app.launcher.show()
    app.apply_show_desktop = lambda: False
    wallpaper = Path(__file__).resolve().parents[2] / "design/wallpapers/terrace.png"
    bar = app.dock = taskbar27.Taskbar(app, None, {"appearance.wallpaper": str(wallpaper)})
    bar.open_app = Mock()
    menu = app.launcher = StartMenu(application=app, launcher=Mock())
    try:
        assert bar.present() and menu.build()
        bar.status.start_clock()
        bar.status.refresh_status(battery=True)
        pump(420)
        if reopen:
            grid = bar.desktop.grid
            assert not grid.layout.history
            send("mousemove", 74, 65, "click", 1)
            assert grid.folder and grid.folder.name == "文档与办公" and len(grid.folder.apps) == 10
            assert grid.title(grid.folder.apps[1]) == "Papyrus"
            capture("desktop-folder-reopened")
        else:
            exercise(bar, menu)
    except Exception:
        capture("desktop-grid-failure")
        raise
    finally:
        bar.status.stop_clock()
        menu.stop()
        bar.stop()


if __name__ == "__main__":
    if os.getenv("MING_DISPOSABLE_X11") != "1":
        raise SystemExit("Use a disposable Xvfb session")
    if sys.argv[1:] == ["--first"]:
        session()
    elif sys.argv[1:] == ["--reopen"]:
        session(reopen=True)
    else:
        with tempfile.TemporaryDirectory() as directory:
            main(Path(directory))
