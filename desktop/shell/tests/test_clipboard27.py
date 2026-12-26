"""剪贴板历史和控制中心的无显示器测试。所有内容均为合成样例。"""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
from ming_shell import clipboard27 as model
from test_dock_render import _install_fake_gi, _restore


class PolicyTests(unittest.TestCase):
    def test_only_explicit_plain_text(self):
        utf8 = "text/plain;charset=utf-8"
        for flags in ((), ("STRING",), ("image/png",), ("text/plain;charset=utf-16",)):
            self.assertIsNone(model.plain_target(flags))
        for extra in ("application/x-kde-passwordManagerHint", "x-kde-passwordManagerHint",
                      "application/x-keepassxc", "application/x-secret", "text/html",
                      "text/uri-list", "image/png", "application/octet-stream", "custom"):
            self.assertIsNone(model.plain_target(("text/plain", extra, utf8)))
        self.assertEqual(model.plain_target(("TARGETS", "TIMESTAMP", "text/plain", utf8)), utf8)
        self.assertEqual(model.plain_target(("text/plain",)), "text/plain")

    def test_declines_sensitive_or_corrupt_text_without_truncation(self):
        for value in ("", "\r\t  ", "验证码 １２３４５６", "您的密码", "OTP 123 456", "123456",
                      "PassWord: example", "ABC!def123", "API_KEY=fake", "a" * 80,
                      "Authorization: Bearer test", "-----BEGIN PRIVATE KEY-----",
                      "https://demo:demo@example.invalid", "https://example.invalid/?key=value",
                      "4111 1111 1111 1111", "普通\x00文本", "双向\u202e控制符"):
            self.assertIsNone(model.filtered(value.encode()), value)
        self.assertIsNone(model.filtered(b"\xff"))
        self.assertIsNone(model.filtered(b" " * model.MAX_BYTES + b"a"))
        self.assertEqual(model.filtered("  本周计划\n继续整理  ".encode()), "  本周计划\n继续整理  ")

    def test_opt_in_bound_and_recency(self):
        history = model.History()
        self.assertFalse(history.enabled)
        self.assertFalse(history.accept(history.changed(), b"draft"))
        history.enabled = True
        for number in range(model.LIMIT + 2):
            self.assertTrue(history.accept(history.changed(), ("草稿 %s" % number).encode()))
        self.assertEqual(len(history.items), model.LIMIT)
        self.assertNotIn("草稿 1", history.items)
        self.assertTrue(history.accept(history.changed(), "草稿 2".encode()))
        self.assertEqual(history.items[0], "草稿 2")
        self.assertEqual(history.items.count("草稿 2"), 1)

    def test_stale_reads_never_repopulate_after_clear_disable_or_new_owner(self):
        history = model.History()
        for change in (history.clear, history.disable, history.changed):
            history.enabled = True
            generation = history.changed()
            change()
            history.enabled = True
            self.assertFalse(history.accept(generation, b"old"))
            self.assertFalse(history.items)


class IntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        saved, _ = _install_fake_gi([])
        try:
            from ming_shell import taskbar27, clipboard_gtk27
            cls.bar, cls.ui = taskbar27, clipboard_gtk27
        finally:
            _restore(saved)

    def panel(self):
        panel = self.ui.ClipboardPanel.__new__(self.ui.ClipboardPanel)
        panel.history = model.History()
        panel.window = Mock()
        panel.window.get_mapped.return_value = False
        panel.window.get_visible.return_value = True
        panel.status = Mock(stopped=False)
        panel.status.owner.application.shell_state.locked = False
        panel.pending = {}
        panel.cancel = panel.timeout = panel.clipboard = panel.listener = None
        panel._empty_body = panel._render = Mock()
        return panel

    def test_only_listen_after_consent_and_discard_in_flight(self):
        panel = self.panel()
        panel.toggle_open = None
        client = panel.window.get_clipboard.return_value
        client.is_local.return_value = False
        panel._show = Mock()
        panel.toggle()
        panel.window.get_clipboard.assert_not_called()
        panel._enable()
        client.connect.assert_called_once_with("changed", panel._changed)
        client.get_formats.assert_not_called()
        client.read_async.assert_not_called()
        panel.cancel = cancel = Mock()
        panel.pending["read"] = Mock()
        generation = panel.history.changed()
        panel._disable()
        self.assertFalse(panel.pending)
        cancel.cancel.assert_called_once()
        client.disconnect.assert_called_once()
        panel._received(generation, b"late")
        self.assertFalse(panel.history.items)
        self.assertIsNone(panel.clipboard)

    def test_rejects_unknown_owner_flags_before_any_read(self):
        panel = self.panel()
        panel._enable()
        client = panel.clipboard
        client.is_local.return_value = False
        client.get_formats.return_value.get_mime_types.return_value = ("text/plain", "secret")
        panel._unlocked = Mock()
        panel._changed(client)
        client.read_async.assert_not_called()
        panel._unlocked.assert_not_called()

    def test_lock_denial_clears_history_and_cancels_display(self):
        panel = self.panel()
        panel._enable()
        panel.history.accept(panel.history.changed(), b"draft")
        panel.pending["open"] = show = Mock()
        panel._checked(False)
        self.assertFalse(panel.history.enabled)
        self.assertFalse(panel.history.items)
        show.assert_not_called()

    def test_reader_limits_every_chunk_and_rejects_oversized(self):
        for pieces, expected in (((b"abc", b"def", b""), b"abcdef"),
                                 ((b"a" * model.MAX_BYTES, b"b"), None)):
            clipboard = Mock()
            stream = Mock()
            cancel = Mock()
            cancel.is_cancelled.return_value = False
            clipboard.read_finish.return_value = (stream, "text/plain")
            clipboard.read_async.side_effect = lambda *a: a[-1](clipboard, None)
            stream.read_bytes_async.side_effect = lambda *a: a[-1](stream, None)
            stream.read_bytes_finish.side_effect = [
                SimpleNamespace(get_data=lambda piece=piece: piece) for piece in pieces]
            done = Mock()
            with patch.object(self.ui, "GLib", Mock(PRIORITY_DEFAULT=0, Error=RuntimeError)):
                self.ui._read(clipboard, "text/plain", cancel, done)
            if expected:
                done.assert_called_once_with(expected)
            else:
                done.assert_not_called()
            self.assertEqual(stream.read_bytes_async.call_args_list[1].args[0],
                             model.MAX_BYTES + 1 - len(pieces[0]))
            stream.close_async.assert_called_once()

    def test_recorder_launch_is_fixed_even_when_video_slot_is_another_app(self):
        target = Mock()
        target.owner.apps = {"video": Mock(exec_argv=["other-player"])}
        with patch.object(self.bar, "RECORDER", Path(__file__)), \
                patch.object(self.bar.dock, "launch_argv", return_value=True) as launch:
            self.bar.Status._tile_clicked(target, None, "recorder")
            launch.assert_called_once_with(["/usr/bin/python3", __file__])
            target.center.popdown.assert_called_once()

    def test_quick_tile_editor_saves_only_listed_ids(self):
        self.assertEqual(self.bar.quick_tiles({"dock": {"quick_tiles":
                         ["/usr/bin/other", [], "display", "display"]}}), ["display"])
        for config in ({}, {"dock": None}, {"dock": {"quick_tiles": []}}):
            self.assertEqual(self.bar.quick_tiles(config), [t[0] for t in self.bar.QUICK_TILES[:6]])
        self.assertEqual(self.bar.quick_tiles({"dock": {"quick_tiles":
                         ["clipboard", "display", "network", "display"]}}),
                         ["clipboard", "display", "network"])
        target = Mock()
        target.choices = {name: Mock() for name in ("display", "clipboard")}
        target.chosen = list(target.choices)
        target.tile_order = target.chosen[:]
        target.settings = {}
        target.size_mode.get_selected.return_value = 4
        target.size.get_value.return_value = 54
        target.opacity.get_value.return_value = 88
        target.edge.get_active.return_value = False
        for option in target.choices.values():
            option.get_active.return_value = False
        with patch.object(self.bar, "write_dock_options") as save:
            self.bar.Status._edit_tiles(target, None)
            save.assert_not_called()
            target.choices["clipboard"].get_active.return_value = True
            self.bar.Status._edit_tiles(target, None)
            options = dict(size_mode="custom", icon_size=54, opacity=88,
                           quick_tiles=["clipboard"], fullscreen_edge=False)
            save.assert_called_once_with(options)
            target.owner.apply_preferences.assert_called_once_with({"dock": options})
