"""三段栏全屏交互、更新摘要、设置和本地拖动。不依赖 X11 或 GTK。"""
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
from ming_shell import dock_model, dock_settings27, dock_updates27, layout27, notify_model
from ming_shell.dock_reveal27 import Reveal


class RevealTests(unittest.TestCase):
    def setUp(self):
        self.monitor = (125, 20, 1024, 768)
        self.plan = layout27.layout(self.monitor, 9)
        self.reveal = Reveal()

    def sample(self, ms, y=787, x=600, pressed=False, menu=False):
        self.reveal.sample(ms, self.monitor, self.plan, (x, y, pressed), menu)
        return self.reveal.visible

    def test_continuous_hover_after_brief_crossing(self):
        self.assertFalse(self.sample(0))
        self.assertFalse(self.sample(230, y=760))
        self.assertFalse(self.sample(250))
        self.assertFalse(self.sample(549))
        self.assertTrue(self.sample(550))
        self.assertTrue(self.sample(1800, y=755))

    def test_menu_keeps_bar_visible_and_resets_leave_timer(self):
        self.reveal.show()
        self.assertTrue(self.sample(0, y=500))
        self.assertTrue(self.sample(799, y=500))
        self.assertTrue(self.sample(1100, y=500, menu=True))
        self.assertTrue(self.sample(8100, y=500, menu=True))
        self.assertTrue(self.sample(8200, y=500))
        self.assertTrue(self.sample(8999, y=500))
        self.assertFalse(self.sample(9000, y=500))

    def test_escape_requires_another_edge_entry(self):
        self.reveal.show()
        self.reveal.dismiss()
        self.assertFalse(self.sample(0))
        self.assertFalse(self.sample(800))
        self.assertFalse(self.sample(850, y=500))
        self.assertFalse(self.sample(900))
        self.assertTrue(self.sample(1200))

    def test_only_primary_monitor_and_enabled_edge(self):
        self.assertFalse(self.sample(0, x=124))
        self.assertFalse(self.sample(400, x=1149))
        self.assertFalse(self.sample(900, y=788))
        self.reveal.edge_enabled = False
        self.assertFalse(self.sample(1000))
        self.assertFalse(self.sample(2000))
        self.reveal.show()
        self.assertTrue(self.sample(2010))

    def test_emulated_touch_swipe_requires_press_from_edge(self):
        self.assertFalse(self.sample(0, y=782))
        self.assertFalse(self.sample(50, y=750, pressed=True))
        self.assertFalse(self.sample(100, y=781, pressed=True))
        self.assertTrue(self.sample(150, y=750, pressed=True))
        self.reveal.dismiss()
        self.reveal.edge_enabled = False
        self.assertFalse(self.sample(200, y=781, pressed=True))
        self.assertFalse(self.sample(250, y=750, pressed=True))


class DockCacheTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "summary-v1.json"
        self.data = dict(schema=1, count=1, apps=[dict(name="ming-recorder", label="铭录")])

    def test_app_summary_and_mixed_updates(self):
        summary = dock_updates27.parse(self.data)
        self.assertEqual(summary.badge, "1")
        self.assertIn("无需重启电脑", summary.details)
        self.data.update(count=2, system_version="27.0", status="offline", checked_at=1760012345)
        summary = dock_updates27.parse(self.data)
        self.assertIn("系统和 1 个应用", summary.title)
        self.assertIn("铭录", summary.details)
        self.assertIn("网络不可用", " ".join(summary.details))
        self.assertNotIn("无需重启电脑", summary.details)
        self.assertIn("上次检查", " ".join(summary.details))

    def test_restart_is_visible_even_without_more_pending_items(self):
        self.data.update(count=0, apps=[])
        self.assertIsNone(dock_updates27.parse(self.data))
        self.data.update(restart_required=True, snoozed_until=1870012345)
        summary = dock_updates27.parse(self.data)
        self.assertEqual(summary.badge, "!")
        self.assertEqual(summary.snoozed_until, 1870012345)

    def test_malformed_mismatched_and_oversize_files_are_ignored(self):
        for content in (None, {}, dict(self.data, schema=True), dict(self.data, count=True),
                        dict(self.data, apps=[None]), dict(self.data, count=77),
                        dict(self.data, apps="bad"), dict(self.data, schema=2)):
            self.assertIsNone(dock_updates27.parse(content))
        for content in (b"\xff", b"{", b"[" * 2500, json.dumps(self.data).encode() +
                        b" " * dock_updates27.MAX_BYTES):
            self.path.write_bytes(content)
            self.assertIsNone(dock_updates27.read_summary(self.path))

    def test_refuse_symlinks_and_nonregular_files(self):
        target = self.path.with_suffix(".real")
        target.write_text(json.dumps(self.data))
        self.assertEqual(dock_updates27.read_summary(target).badge, "1")
        self.path.symlink_to(target)
        self.assertIsNone(dock_updates27.read_summary(self.path))
        pipe = self.path.with_suffix(".fifo")
        os.mkfifo(pipe)
        self.assertIsNone(dock_updates27.read_summary(pipe))

    def test_dnd_startup_toggle_settings_reload_and_disabled_service(self):
        service = SimpleNamespace(model=notify_model.NotificationModel())
        marker = self.path.with_name("dnd")
        marker.touch()
        with patch.object(dock_settings27, "cache_path", return_value=self.path), \
                patch.object(dock_settings27, "settings_path", return_value=self.path):
            self.assertFalse(dock_settings27.apply_dnd(service, {}))
            self.assertFalse(marker.exists())
            dock_settings27.write_dnd(True)
            saved = json.loads(self.path.read_text())
            self.assertEqual(saved, {"notifications": {"dnd": True}})
            self.assertTrue(dock_settings27.apply_dnd(service, saved))
            self.assertTrue(marker.exists())
            service.model.set_dnd(False)
            self.assertFalse(dock_settings27.sync_dnd(service))
            self.assertFalse(marker.exists())
            with patch.object(service.model, "is_dnd_active", return_value=True):
                self.assertTrue(dock_settings27.sync_dnd(service))
                self.assertTrue(marker.exists())
            self.assertFalse(dock_settings27.apply_dnd(None, saved))
            self.assertFalse(marker.exists())

    def test_settings_preserve_unknown_values_and_refuse_invalid_json(self):
        with patch.object(dock_settings27, "settings_path", return_value=self.path):
            self.path.write_text('{"oobe":{"completed":true}, "dock":{"show_trash":false}}')
            dock_settings27.write_dock_option("fullscreen_edge", False)
            dock_settings27.write_dock_option("pinned", ["a", "b"])
            self.assertEqual(json.loads(self.path.read_text()), {
                "oobe": {"completed": True},
                "dock": {"show_trash": False, "fullscreen_edge": False, "pinned": ["a", "b"]}})
            self.path.write_text("{bad")
            with self.assertRaises(ValueError):
                dock_settings27.write_dock_option("fullscreen_edge", True)
            self.assertEqual(self.path.read_text(), "{bad")


class LocalPinTests(unittest.TestCase):
    def test_drag_authority_and_order(self):
        from test_dock_render import _install_fake_gi, _restore
        saved, _ = _install_fake_gi([])
        try:
            from ming_shell import taskbar27
            bar = taskbar27.Taskbar.__new__(taskbar27.Taskbar)
            entry = dock_model.parse_desktop("[Desktop Entry]\nName=Sample\nType=Application\n"
                                             "Exec=sample\n", app_id="sample", desktop_file="sample.desktop")
            grid = SimpleNamespace(drag=("sample", "launcher", "test-token"), layout=Mock())
            bar.desktop = SimpleNamespace(grid=grid)
            bar._pinned = [("first", "first.desktop")]
            bar._buttons = bar._items = []
            bar._persist_pinned = Mock()
            bar.refresh = Mock()
            with patch.object(taskbar27.dock, "read_desktop_entries", return_value=[entry]) as scan:
                self.assertFalse(bar._drop_app(None, "sample", 0, 0))
                scan.assert_not_called()
                self.assertTrue(bar._drop_app(None, "test-token", 0, 0))
                self.assertFalse(bar._drop_app(None, "test-token", 0, 0))
            self.assertEqual(list(dict(bar._pinned)), ["first", "sample"])
            bar._drag_pin = ("sample", "second-token")
            item = SimpleNamespace(app_id="first")
            self.assertFalse(bar._on_drop(None, "sample", 0, 0, item))
            self.assertTrue(bar._on_drop(None, "second-token", 0, 0, item))
            self.assertFalse(bar._on_drop(None, "second-token", 0, 0, item))
            self.assertEqual(list(dict(bar._pinned)), ["sample", "first"])
            self.assertEqual(bar._persist_pinned.call_count, 2)
        finally:
            _restore(saved)
