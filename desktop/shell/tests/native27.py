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
from ming_shell import notify_model, status_model, taskbar27, x11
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


def bounds(widget, parent):
    ok, rect = widget.compute_bounds(parent)
    assert ok and rect.get_width() > 0 and rect.get_height() > 0
    return rect.get_x(), rect.get_y(), rect.get_width(), rect.get_height()


def assert_hits(widget, parent, point, origin):
    x, y, w, h = bounds(widget, parent)
    px, py = point[0] - origin[0], point[1] - origin[1]
    assert x <= px < x + w and y <= py < y + h, (point, origin, x, y, w, h)


def check_dock(taskbar):
    plan = taskbar.plan
    for surface, rect in zip(taskbar.surfaces, (plan.left, plan.middle, plan.right)):
        actual = x11.get_geometry(surface.ming_xid)
        assert actual == tuple(n * surface.get_scale_factor() for n in rect), (actual, rect)
    assert_hits(taskbar.left_box.get_first_child(), taskbar.left, plan.start, plan.left)
    if plan.overview:
        assert_hits(taskbar.left_box.get_last_child(), taskbar.left, plan.overview, plan.left)
        overview = taskbar.left_box.get_last_child().get_child()
        assert max(overview.get_width(), overview.get_height()) <= 21
        assert taskbar.status.bell.get_child().get_width() <= 19
    assert_hits(taskbar.status.clock_button, taskbar.status.window, plan.control, plan.right)
    for index, widget in enumerate(taskbar._buttons):
        assert_hits(widget, taskbar.window, plan.center(index, taskbar.separator_before), plan.middle)
        _, _, width, height = bounds(widget, taskbar.window)
        assert min(width, height) >= plan.hit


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
        check_dock(taskbar)
        taskbar.left_box.get_first_child().emit("clicked")
        capture("start")
        assert menu.visible and menu.window.get_mapped() and menu._rows
        assert menu.panel.get_width() <= taskbar.monitor[2]
        assert menu.panel.get_height() + menu.panel.get_margin_bottom() <= taskbar.monitor[3]
        x, y, w, h = bounds(menu.search_entry, menu.panel)
        assert x >= 20 and y >= 20 and menu.panel.get_width() - x - w >= 20 and h >= 44
        assert_hits(menu.footer.get_last_child(), menu.window, taskbar.plan.power, taskbar.monitor)
        assert menu.window.get_focus() in (menu.search_entry, menu.search_entry.get_delegate())
        with patch.object(menu, "activate_selected") as selected:
            menu.search_entry.get_delegate().emit("preedit-changed", "wangluo")
            assert not menu.search_hint.get_visible()
            assert not menu._navigate(None, Gdk.KEY_Down, 0, 0)
            assert not menu._navigate(None, Gdk.KEY_Return, 0, 0)
            menu.search_entry.get_delegate().emit("preedit-changed", "")
            menu.search_entry.emit("activate")
            selected.assert_not_called()
            menu._navigate(None, Gdk.KEY_Return, 0, 0)
            menu.search_entry.emit("activate")
            selected.assert_called_once()
        original = [item.app_id for item in menu.apps]
        menu.search_entry.set_text("no-match-ming-27-zzzz")
        assert not menu.search_hint.get_visible()
        pump()
        assert not menu.apps
        menu.search_entry.set_text("")
        pump()
        assert [item.app_id for item in menu.apps] == original
        # Exercise both context handlers on the replacement row. The old
        # widget may already have been finalized when the menu was filtered.
        current = menu._rows[0]
        controls = current.observe_controllers()
        active = [controls.get_item(i) for i in range(controls.get_n_items())]
        secondary = next(item for item in active
                         if isinstance(item, Gtk.GestureClick) and item.get_button() == 3)
        with patch.object(menu, "_row_menu") as context:
            secondary.emit("pressed", 1, 1., 1.)
            context.assert_called_once_with(current, menu.apps[0], 0)
            context.reset_mock()
            for item in active:
                if isinstance(item, Gtk.EventControllerKey):
                    item.emit("key-pressed", Gdk.KEY_Menu, 0, Gdk.ModifierType(0))
            context.assert_called_once_with(current, menu.apps[0], 0)
        del current, controls, active, secondary
        menu.panel.get_last_child().get_last_child().emit("clicked")
        capture("power")
        assert not menu.visible and status.power.window.get_mapped()
        assert status.power.window.get_child().get_width() <= taskbar.monitor[2]
        assert set(status._menu_buttons) == {"lock", "suspend", "reboot", "shutdown"}
        assert status._menu_buttons["suspend"].get_visible()
        assert "注销" not in status.power.reminder.get_text()
        restricted = {"reachable": True, "methods": ["Lock", "Reboot", "Shutdown", "Hibernate", "Logout"]}
        status.apply_menu(status_model.menu_view(restricted))
        assert not status._menu_buttons["suspend"].get_visible()
        status.apply_menu(status._snapshot.menu)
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
        previous_session=status.collector._session_raw
        status.collector._session_raw={"reachable":False, "methods":[]}
        status.refresh_status()
        with patch.object(status.collector,"probe_session",
                          side_effect=lambda:setattr(status.collector,"_session_raw",previous_session)) as fresh:
            status.open_power("logout")
            fresh.assert_called_once()
        dispatch.assert_not_called()
        assert "请先保存" in status.power.reminder.get_text()
        assert status._pending_item and status._pending_item.key == "logout"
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
        popup = status.center.get_surface()
        x, y, width, height = bounds(status.center_scroll, status.center)
        right = taskbar.plan.right[0] + popup.get_position_x() + x + width + 21
        assert right <= taskbar.monitor[0] + taskbar.monitor[2] - 16, (right, taskbar.monitor)
        assert len(status.chosen) == 6
        status.tiles["dnd"].emit("clicked")
        assert app.notifications.model.dnd
        status.tiles["dnd"].emit("clicked")
        assert not app.notifications.model.dnd
        # 只写测试替身，验证快速拖动合并及真实读回值覆盖 UI 预览值。
        state = dict(ok=True, target="mock-panel", level=50, minimum=5, label="内屏")
        with patch.object(taskbar27.status_collect, "write_control",
                          return_value=dict(state, level=57)) as setter:
            status._apply_reading("brightness", state)
            scale, value, _ = status.sliders["brightness"]
            scale.set_value(55)
            scale.set_value(58)
            pump()
            setter.assert_called_once_with("brightness", 58, runner=status.collector.runner,
                                           expected="mock-panel", toggle=False)
            assert value.get_text() == "57%"
        status.center.popdown()
        pump()
        for mode in ("large", "compact", "custom", "auto"):
            taskbar.apply_preferences({"dock": {"size_mode": mode, "icon_size": 64, "opacity": 88},
                                       "appearance": {"theme": "dark" if mode == "large" else "light",
                                                      "lightweight": mode == "compact"}})
            capture("dock-" + mode)
            check_dock(taskbar)
        print("native27 OK", taskbar.monitor, "apps", len(original), "session calls", dispatch.call_count)
    finally:
        status.stop_clock()
        menu.stop()
        taskbar.stop()


if __name__ == "__main__":
    main()
