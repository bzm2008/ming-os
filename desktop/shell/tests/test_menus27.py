"""面板状态回归。无需图形环境、会话服务或真实硬件。"""

import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
sys.path.insert(0, os.path.dirname(_HERE))

from test_dock_render import _install_fake_gi, _restore
from ming_shell import status_model


class Menus27Tests(unittest.TestCase):
    def test_status_popovers_clear_the_whole_tray_not_only_the_button(self):
        target = SimpleNamespace(window=Mock())
        for top in (0, 13, 19, 22):
            popup = Mock()
            rect = Mock()
            rect.get_y.return_value = top
            popup.get_parent.return_value.compute_bounds.return_value = True, rect
            self.status._show_popover(target, popup)
            popup.set_offset.assert_called_once_with(0, -top - 10)
            popup.popup.assert_called_once_with()

    @classmethod
    def setUpClass(cls):
        saved, _ = _install_fake_gi([])
        try:
            from ming_shell import taskbar27, menus27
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
                                 control_message=Mock(), _set_reading=Mock())
        self.status._readback(target, "volume", False, 12)
        target._set_reading.assert_called_once_with("volume", 12)
        target.control_message.set_visible.assert_called_once_with(True)
        self.assertFalse(target.writing)
