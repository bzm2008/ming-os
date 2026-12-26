#!/usr/bin/env python3
"""Debian/X11 native smoke test. Run in a fresh display with dbus-run-session.

MING_UI_EVIDENCE_DIR=/tmp/ming27 GSK_RENDERER=cairo python3 desktop/shell/tests/native27.py
The Session1 dispatcher is replaced before showing any surface.
"""

import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ming_shell import notify_model, status_model, taskbar27
from ming_shell.menus27 import StartMenu


def pump():
    loop = GLib.MainLoop()
    GLib.timeout_add(340, loop.quit)
    loop.run()


def capture(name):
    pump()
    root = os.environ.get("MING_UI_EVIDENCE_DIR")
    if root:
        path = Path(root)
        path.mkdir(parents=True, exist_ok=True)
        subprocess.run(["import", "-window", "root", str(path / (name + ".png"))],
                       check=True, timeout=15)


def main():
    Gtk.init()
    app = Gtk.Application(flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.register(None)
    app.notifications = SimpleNamespace(model=notify_model.NotificationModel())
    app.shell_service = None
    app.apply_toggle_launcher = lambda: app.launcher.toggle()
    app.apply_show_launcher = lambda: app.launcher.show()
    app.apply_show_desktop = lambda: False
    taskbar = app.dock = taskbar27.Taskbar(app, None, {})
    menu = app.launcher = StartMenu(application=app)
    status = taskbar.status
    dispatch = status.collector.dispatch = Mock(return_value=(True, "test double"))
    status.collector.probe_session = lambda: None
    status.collector._session_raw = {
        "reachable": True, "methods": list(status_model.CONTRACT_SESSION_METHODS)}
    try:
        taskbar.present()
        status.start_clock()
        status.refresh_status(battery=True)
        assert menu.build()
        pump()
        taskbar.left_box.get_first_child().emit("clicked")
        capture("start")
        assert menu.visible and menu.window.get_mapped() and menu._rows
        assert menu.panel.get_width() <= taskbar.monitor[2]
        assert menu.panel.get_height() + menu.panel.get_margin_bottom() <= taskbar.monitor[3]
        original = [item.app_id for item in menu.apps]
        menu.search_entry.set_text("no-match-ming-27-zzzz")
        pump()
        assert not menu.apps
        menu.search_entry.set_text("")
        pump()
        assert [item.app_id for item in menu.apps] == original
        menu.panel.get_last_child().get_last_child().emit("clicked")
        capture("power")
        assert not menu.visible and status.power.window.get_mapped()
        assert status.power.window.get_child().get_width() <= taskbar.monitor[2]
        assert status._menu_buttons["shutdown"].get_sensitive()
        status._menu_buttons["shutdown"].emit("clicked")
        assert status._pending_item and status._pending_item.key == "shutdown"
        dispatch.assert_not_called()
        status.power.cancel.emit("clicked")
        assert status._pending_item is None
        status.power.cancel.emit("clicked")
        assert not status.power.window.get_visible()
        dispatch.assert_not_called()
        # 撤回能力必须清除已显示的确认，之后的确定事件也不得发出请求。
        status.open_power("logout")
        assert status._pending_item
        status.apply_menu(status_model.menu_view({"reachable": False}))
        assert not status._pending_item
        status._confirm_ok_button.emit("clicked")
        dispatch.assert_not_called()
        status.close_power()
        # The first login probe can run before the parent reaches "running".
        # Discard the stale unavailable state without replaying a user action.
        status.collector._session_raw = {"reachable":False,"methods":[]}
        status.refresh_status()
        response={"reachable": True,"methods":list(status_model.CONTRACT_SESSION_METHODS)}
        with patch.object(status.collector.session, "probe", return_value=response) as probe:
            status.open_power()
            pump()
            assert probe.called and status._menu_buttons["shutdown"].get_sensitive()
            assert status._pending_item is None
            dispatch.assert_not_called()
            status._menu_buttons["shutdown"].emit("clicked")
            assert "关机" in status._confirm_ok_button.get_label()
            status.power.cancel.emit("clicked")
            dispatch.assert_not_called()
            status.close_power()
        status._network_button.emit("clicked")
        capture("dock")
        assert status.center.get_mapped()
        status.tiles["dnd"].emit("clicked")
        assert app.notifications.model.dnd
        status.tiles["dnd"].emit("clicked")
        assert not app.notifications.model.dnd
        # 只写测试替身，验证快速拖动合并及真实读回值覆盖 UI 预览值。
        with patch.object(taskbar27.status_collect, "set_brightness_percent",
                          return_value=(True, "mock")) as setter, \
                patch.object(taskbar27.status_collect, "read_brightness_percent", return_value=57):
            status._set_reading("brightness", 50)
            scale, value, _ = status.sliders["brightness"]
            scale.set_value(55)
            scale.set_value(58)
            pump()
            setter.assert_called_once_with(58)
            assert value.get_text() == "57%"
        status.center.popdown()
        pump()
        print("native27 OK", taskbar.monitor, "apps", len(original), "session calls", dispatch.call_count)
    finally:
        status.stop_clock()
        menu.stop()
        taskbar.stop()


if __name__ == "__main__":
    main()
