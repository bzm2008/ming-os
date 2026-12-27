"""剪贴板历史和控制中心的无显示器测试。所有内容均为合成样例。"""
from pathlib import Path
import struct
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import zlib

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
from ming_shell import clipboard27 as model
from test_dock_render import _install_fake_gi, _restore


class PolicyTests(unittest.TestCase):
    @staticmethod
    def png(width=1, height=1, extra=b""):
        def chunk(kind, data):
            return (struct.pack(">I", len(data)) + kind + data +
                    struct.pack(">I", zlib.crc32(kind + data)))
        head = chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        pixels = chunk(b"IDAT", zlib.compress(b"\0\x11\x88\x66"))
        return b"\x89PNG\r\n\x1a\n" + head + extra + pixels + chunk(b"IEND", b"")

    def setUp(self):
        self.now = 0
        self.history = model.History(lambda: self.now)
        self.history.enabled = True

    def test_multiple_mime_types_cannot_bypass_sensitive_marker(self):
        for target in (model.URI, model.GNOME_FILES, model.PNG):
            self.assertIsNone(model.choose_target([target]))
            self.assertEqual(model.choose_target([target], True), target)
            for extra in ("application/x-kde-passwordManagerHint", "application/x-secret",
                          "application/x-keepassxc", "text/html", "custom"):
                self.assertIsNone(model.choose_target([target, extra], True))
        self.assertIsNone(model.choose_target([model.PNG, "text/plain"], True))
        self.assertEqual(model.choose_target([model.PNG, "image/jpeg"], True), model.PNG)
        self.assertEqual(model.choose_target([model.URI, model.GNOME_FILES, "text/plain"], True),
                         model.GNOME_FILES)

    def test_raw_target_check_rejects_markers_filtered_out_by_gdk(self):
        targets = ["TARGETS", "TIMESTAMP", "text/plain", "UTF8_STRING"]
        self.assertTrue(model.matches_raw_targets(targets, "text/plain;charset=utf-8"))
        for raw in ([], ["UTF8_STRING"], targets + ["x-kde-passwordManagerHint"],
                    targets + ["SECRET"], targets + ["untrusted/format"],
                    [model.PNG], [model.URI, "text/plain"], targets * 33):
            self.assertFalse(model.matches_raw_targets(raw, "text/plain"))
        self.assertFalse(model.matches_raw_targets([model.URI, model.GNOME_FILES], model.URI))

    def test_attachment_opt_in_and_metadata_and_size_guards(self):
        h = self.history
        self.assertFalse(h.accept(h.changed(), self.png(), model.PNG))
        h.set_media(True)
        valid = self.png()
        for data in (b"not png", valid[:-1], valid + b"x", valid[:-6] + b"X" + valid[-5:],
                     self.png(4096, 4096), self.png(0, 1),
                     self.png(extra=struct.pack(">I4sI", 0, b"tEXt", zlib.crc32(b"tEXt"))),
                     valid + b" " * model.MAX_PNG):
            self.assertFalse(h.accept(h.changed(), data, model.PNG))
        self.assertTrue(h.accept(h.changed(), valid, model.PNG))
        self.assertEqual(h.items[0].data, valid)
        self.assertIn("1 × 1", model.preview(h.items[0]))
        self.assertTrue(h.pin(h.items[0]))
        pending = h.changed()
        h.set_media(False)
        self.assertFalse(h.items or h.when or h.pins)
        self.assertFalse(h.accept(pending, valid, model.PNG))

    def test_local_references_only_no_cuts_no_hidden_or_credential_paths(self):
        h = self.history
        h.set_media(True)
        uri = b"file:///tmp/Plain%20file.txt"
        for data in (b"file://remote/path", b"smb://remote/share", b"file:////remote/path",
                     b"file:///tmp/.ssh/public", b"file:///tmp/%2E%2e/x", b"file:///tmp/test%00.txt",
                     b"file:///tmp/api%5Fkey.txt", b"file:///tmp/key%2Epem", b"file:///a?x=1",
                     b"file:///%ff", b"file:///%xx", b"\xff", (uri+b"\r\n") * 17):
            self.assertFalse(h.accept(h.changed(), data, model.URI), data)
        self.assertFalse(h.accept(h.changed(), b"cut\n" + uri, model.GNOME_FILES))
        self.assertTrue(h.accept(h.changed(), b"copy\n" + uri, model.GNOME_FILES))
        self.assertEqual(h.items[0].mime, model.URI)
        self.assertEqual(h.items[0].data, uri + b"\r\n")
        self.assertEqual(h.matching("ＰＬＡＩＮ"), h.items)
        self.assertFalse(h.matching("tmp"))
        h.disable()
        self.assertFalse(h.media or h.items or h.when)

    def test_pin_search_recency_expiry_removal_and_clear(self):
        h = self.history
        for i in range(model.LIMIT + 2):
            self.assertTrue(h.accept(h.changed(), f"草稿 {i}".encode()))
            if i < model.MAX_PINNED:
                self.assertTrue(h.pin(h.items[0]))
        self.assertFalse(h.pin(h.items[0]))
        self.assertEqual(h.matching("草稿")[0], f"草稿 {model.MAX_PINNED - 1}")
        self.assertNotIn(f"草稿 {model.MAX_PINNED}", h.items)
        self.assertEqual(len(h.items), len(h.when))
        self.now = model.TTL
        self.assertTrue(h.expire())
        self.assertEqual(set(h.items), h.pins)
        h.remove("草稿 0")
        self.assertNotIn("草稿 0", h.pins)
        self.now = model.PIN_TTL
        self.assertTrue(h.expire())
        self.assertFalse(h.items or h.pins or h.when)
        self.assertFalse(h.pin("草稿 1"))

    def test_total_quota_and_duplicate_refresh(self):
        h = self.history
        with patch.object(model, "MAX_TOTAL", 8):
            self.assertTrue(h.accept(h.changed(), b"abcd"))
            h.pin("abcd")
            self.assertTrue(h.accept(h.changed(), b"abcd"))
            self.assertTrue(h.accept(h.changed(), b"123"))
            self.assertFalse(h.accept(h.changed(), b"hello"))
            self.assertTrue(h.accept(h.changed(), b"test"))
        self.assertEqual(h.matching(), ["abcd", "test"])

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

    def test_declines_stale_copy_and_timed_out_read(self):
        panel = self.panel()
        panel._enable()
        panel.notice = panel.rows = None
        panel.history.accept(panel.history.changed(), b"draft")
        panel._unlocked = lambda k, cb: panel.pending.update({k: cb})
        panel._copy(0)
        panel.history.remove("draft")
        panel.pending["copy"]()
        panel.clipboard.set.assert_not_called()
        generation = panel.history.changed()
        panel.cancel = cancel = Mock()
        panel._expired()
        cancel.cancel.assert_called_once()
        panel._received(generation, b"stale")
        self.assertFalse(panel.history.items)

    def test_raw_probe_results_are_bound_to_their_original_owner_generation(self):
        panel = self.panel()
        panel._enable()
        panel._unlocked, panel._start = Mock(), Mock()
        request = (panel.history.changed(), "text/plain")
        panel.pending["read"] = request
        panel._checked(True, request, False)
        panel._start.assert_not_called()
        newer = (panel.history.changed(), "text/plain")
        panel.pending["read"] = newer
        panel._checked(True, request, True)
        panel._start.assert_not_called()
        panel._unlocked.assert_called_once_with("read", newer)
        panel.pending["read"] = newer
        panel._checked(True, newer, True)
        panel._start.assert_called_once_with(*newer)

    def test_no_duplicate_rows_for_recopied_pins_and_disable_revokes_copy(self):
        panel = self.panel()
        panel._enable()
        panel.history.accept(panel.history.changed(), b"draft")
        panel.history.pin("draft")
        panel.history.accept(panel.history.changed(), b"draft")
        self.assertEqual(panel.history.matching(), ["draft"])
        panel._unlocked = lambda k, cb: panel.pending.update({k: cb})
        panel._copy(0)
        panel._disable()
        self.assertNotIn("copy", panel.pending)
        self.assertFalse(panel.history.pins)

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
