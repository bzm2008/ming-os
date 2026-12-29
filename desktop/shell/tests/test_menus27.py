"""面板状态回归。无需图形环境、会话服务或真实硬件。"""

import os
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
sys.path.insert(0, os.path.dirname(_HERE))

from test_dock_render import _install_fake_gi, _restore
from ming_shell import status_model, layout27


class Menus27Tests(unittest.TestCase):
    def test_launcher_labels_use_settings_body_size_at_each_text_factor(self):
        css = (Path(_HERE).parent / "ming_shell/art27/shell.css").read_text()
        for factor in (1, 1.25, 1.5, 1.75, 2):
            with self.subTest(factor=factor):
                rendered = layout27.text_styles(css, factor)
                caption = rendered.split(".ming27 .app27 {", 1)[1].split("}", 1)[0]
                self.assertIn('font-family: "Noto Sans CJK SC", sans-serif;', caption)
                self.assertIn(f"font-size: {15 * factor:g}px;", caption)

    def test_status_popovers_clear_the_whole_tray_not_only_the_button(self):
        plan = layout27.layout((0, 0, 1280, 800), 10)
        target = SimpleNamespace(window=Mock(), owner=SimpleNamespace(plan=plan, reduced=True))
        for top in (0, 13, 19, 22):
            popup = Mock()
            rect = Mock()
            rect.get_y.return_value = top
            rect.get_x.return_value = 132
            rect.get_width.return_value = 74
            popup.get_child.return_value.measure.return_value = (330, 330, -1, -1)
            popup.get_parent.return_value.compute_bounds.return_value = True, rect
            self.status._show_popover(target, popup)
            popup.set_offset.assert_called_once_with(plan.popup_offset(169, 372), -top - 12)
            popup.popup.assert_called_once_with()

    @classmethod
    def setUpClass(cls):
        saved, _ = _install_fake_gi([])
        try:
            from ming_shell import taskbar27, menus27
            cls.taskbar = taskbar27
            cls.status = taskbar27.Status
            cls.menus = menus27
        finally:
            _restore(saved)

    def test_ready_session_cannot_override_a_more_recent_denial(self):
        from ming_shell import status_collect
        service = status_collect.StatusCollector()
        first = service.session_state()
        granted = {"reachable":True,"methods":list(status_model.CONTRACT_SESSION_METHODS)}
        self.assertIsNone(service.accept_ready_session(first, {"reachable":False}))
        service._session_raw = {"reachable":False,"methods":[]}
        self.assertIsNone(service.accept_ready_session(first, granted))
        self.assertFalse(service.session_state()["reachable"])
        menu = service.accept_ready_session(service.session_state(), granted)
        self.assertTrue(status_model.menu_item(menu,"shutdown").enabled)

    def test_disabled_action_never_dispatches_even_if_invoked_directly(self):
        collector = Mock()
        target = SimpleNamespace(
            collector=collector, show_reason=Mock(),
            _snapshot=SimpleNamespace(menu=status_model.menu_view({"reachable": False})))
        self.assertFalse(self.status.dispatch_menu(target, "shutdown"))
        collector.dispatch.assert_not_called()
        target.show_reason.assert_called_once()

    def test_recent_documents_exclude_remote_and_private_uris(self):
        def document(uri, local, private):
            return SimpleNamespace(get_private_hint=lambda: private, is_local=lambda: local,
                                   get_uri=lambda: uri, get_modified=lambda: 82,
                                   get_display_name=lambda: "报告")
        manager = Mock()
        manager.get_default.return_value.get_items.return_value = [
            document("file:///hidden", True, True),
            document("https://example.invalid/remote", False, False),
            document("file:///report", True, False),
        ]
        file = Mock()
        file.new_for_uri.return_value.get_path.return_value = __file__
        with patch.object(self.menus.Gtk, "RecentManager", manager, create=True), \
                patch.object(self.menus.Gtk, "Settings", Mock(), create=True), \
                patch.object(self.menus.Gio, "File", file, create=True):
            self.assertEqual(self.menus.recent_files(), [(82, "报告", "file:///report")])
        file.new_for_uri.assert_called_once_with("file:///report")

    def test_unavailable_backlight_disables_slider_and_blocks_writeback(self):
        scale, label = Mock(), Mock()
        target = SimpleNamespace(writing=set(), pending={}, sliders={"brightness": (scale, label, 42)})
        self.status._set_reading(target, "brightness", None)
        scale.set_sensitive.assert_called_once_with(False)
        scale.handler_block.assert_called_once_with(42)
        scale.handler_unblock.assert_called_once_with(42)
        label.set_text.assert_called_once_with("不可用")
        target.pending["brightness"] = 101
        self.status._set_reading(target, "brightness", 36)
        scale.set_value.assert_called_once_with(0)

    def test_failed_write_reads_actual_value_and_shows_error(self):
        target = SimpleNamespace(writing={"volume"}, stopped=False, pending={},
                                 targets={"volume": "speaker"}, _message=Mock(), _apply_reading=Mock())
        result = dict(ok=False, level=12, target="headphones", reason="设备已切换")
        self.status._readback(target, "volume", result)
        target._apply_reading.assert_called_once_with("volume", result)
        target._message.assert_called_once_with("设备已切换")
        self.assertFalse(target.writing)
        self.assertFalse(target.targets)

    def test_muting_is_distinct_from_zero_and_keeps_the_real_slider_position(self):
        target = self.status.__new__(self.status)
        scale, label = Mock(), Mock()
        target.stopped = False
        target.pending, target.readings, target.probes, target.writing = {}, {}, {}, set()
        target.sliders = {"volume": (scale, label, 1)}
        target.devices, target.tiles, target.tile_labels = ({"volume": Mock()} for _ in range(3))
        target.mute = Mock()
        reading = dict(level=47, muted=True, label="耳机", description="USB Audio", target="sink:4")
        target._apply_reading("volume", reading)
        scale.set_value.assert_called_once_with(47)
        label.set_text.assert_called_with("已静音")
        target.tile_labels["volume"].set_text.assert_called_once_with("耳机")
        self.assertIn("USB Audio", target.devices["volume"].set_tooltip_text.call_args[0][0])
        target._apply_reading("volume", dict(reading, level=0, muted=False))
        label.set_text.assert_called_with("0%")
        scale.set_value.assert_called_with(0)

    def test_drag_keeps_original_device_until_last_write(self):
        target = self.status.__new__(self.status)
        scale = Mock()
        scale.get_value.return_value = 60
        target.stopped = False
        target.pending, target.targets, target.probes, target.writing = {}, {}, {}, set()
        target.sliders = {"volume": (scale, Mock(), 1)}
        target.readings = {"volume": {"target": "speaker"}}
        with patch.object(self.taskbar.GLib, "timeout_add", return_value=42, create=True):
            target._queue_change(scale, "volume")
            target._apply_reading("volume", {"target": "earphones", "level": 5})
            target._queue_change(scale, "volume")
            self.assertEqual(target.targets["volume"], "speaker")
            self.assertEqual(target.readings["volume"]["target"], "speaker")
            self.assertEqual(target.pending, {"volume": 42})

    def test_search_routes_use_fixed_page_ids_and_leave_composition_to_ime(self):
        app = SimpleNamespace(exec_argv=["ming-settings"])
        for query, page in (("时间", "time"), ("音量", "levels"), ("屏幕", "display"),
                            (" Wi-Fi ", "network")):
            hit = self.menus.settings_result(app, query)
            self.assertEqual(hit.exec_argv, ["ming-settings", "--page", page])
        self.assertIsNone(self.menus.settings_result(app, "时间 --page hardware"))
        self.assertIsNone(self.menus.settings_result(None, "网络"))
        target = SimpleNamespace(preedit=True, activate_selected=Mock())
        self.menus.StartMenu._activate_search(target, Mock())
        target.activate_selected.assert_not_called()

    def test_reopening_reuses_catalog_and_rescans_after_change(self):
        start = self.menus.StartMenu.__new__(self.menus.StartMenu)
        start._entries_provider = None
        start._snapshot = None
        start._fit, start.owner = Mock(), Mock()
        app = self.menus.dock_model.parse_desktop(
            "[Desktop Entry]\nType=Application\nName=文档\nExec=editor\n", app_id="editor")
        start.owner._entries = [app]
        with patch.object(self.menus, "recent_files", return_value=[]), patch.object(
                self.menus.launcher_model, "scan_entries") as scan:
            self.assertEqual(start.refresh_apps()[0].name, "文档")
            self.assertEqual(start.refresh_apps()[0].name, "文档")
            start.owner._entries = []
            self.assertEqual(start.refresh_apps(), [])
            scan.assert_not_called()

    def test_pin_move_remove_keeps_the_dock_order(self):
        menu = self.menus.StartMenu.__new__(self.menus.StartMenu)
        menu.owner = Mock()
        menu.owner._pinned = [("a", "a.desktop"), ("b", "b.desktop")]
        menu._entries = menu._apps = []
        menu._render = menu._focus_search = Mock()
        app = SimpleNamespace(app_id="c", desktop_file="c.desktop")
        for operation, order in (("pin", "abc"), ("earlier", "acb"), ("later", "abc"),
                                 ("later", "abc"), ("unpin", "ab")):
            menu._manage(app, operation)
            self.assertEqual(list(dict(menu.owner._pinned)), list(order))
        self.assertEqual(menu.owner._persist_pinned.call_count, 4)
