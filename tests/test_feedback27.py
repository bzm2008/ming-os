"""No real endpoints, accounts, network names or user files."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("feedback27", ROOT / "assets/ming-feedback27.py")
feedback = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(feedback)
EXAMPLE = feedback.Draft("a" * 32, "E_WIFI_INLINE", "27.0.0-alpha.1", "2026-12-25T01:38Z",
                         note="测试备注\nSSID=demo-only\npassword=hidden\n/home/sample/secret.txt")
RECEIPT = "c" * 32


class FeedbackPrivacy(unittest.TestCase):
    def test_only_closed_vocabulary_reaches_transport(self):
        transport = mock.Mock(return_value=(201, json.dumps({"ok": True, "report_id": RECEIPT}).encode()))
        with self.assertRaises(PermissionError):
            feedback.submit(EXAMPLE, transport=transport)
        transport.assert_not_called()
        sent = feedback.submit(EXAMPLE, confirmed=True, transport=transport)
        sent_bytes = transport.call_args.args[0]
        self.assertEqual(sent_bytes, feedback.wire_bytes(EXAMPLE))
        self.assertEqual(set(json.loads(sent_bytes)), {"schema", "summary", "component", "step", "error_code",
                                                       "version", "recorded_at", "reproduced"})
        self.assertEqual("ming.diagnostic.v1", json.loads(sent_bytes)["schema"])
        self.assertEqual(RECEIPT, sent.receipt)
        for private in ("ssid", "password", "demo-only", "hidden", "sample", "测试备注", "bundle", EXAMPLE.key):
            self.assertNotIn(private, sent_bytes.decode().lower())
        with self.assertRaises(PermissionError):
            feedback.submit(sent, confirmed=True, transport=transport)
        transport.assert_called_once()

    def test_unverified_service_cannot_make_a_connection(self):
        with mock.patch.object(feedback, "delivery_enabled", return_value=False), \
                mock.patch.object(feedback.http.client, "HTTPSConnection") as connect:
            with self.assertRaises(PermissionError):
                feedback.submit(EXAMPLE, confirmed=True)
            connect.assert_not_called()

    def test_json_protocol_no_redirect_or_attachments(self):
        with mock.patch.object(feedback, "delivery_enabled", return_value=True), \
                mock.patch.object(feedback.http.client, "HTTPSConnection") as connect:
            client = connect.return_value
            response = client.getresponse.return_value
            response.status = 201
            response.read.return_value = json.dumps({"ok": True, "report_id": RECEIPT}).encode()
            self.assertEqual(RECEIPT, feedback.submit(EXAMPLE, confirmed=True).receipt)
            self.assertEqual("ming.sca-hub.cn", connect.call_args.args[0])
            self.assertEqual(("POST", "/api/ming-diagnostics/reports"), client.request.call_args.args)
            self.assertEqual(feedback.wire_bytes(EXAMPLE), client.request.call_args.kwargs["body"])
            self.assertEqual({"Content-Type": "application/json; charset=utf-8", "Accept": "application/json", "X-Ming-Consent": "reviewed-v1"},
                             client.request.call_args.kwargs["headers"])
            client.close.assert_called_once()
            response.status = 307
            with self.assertRaises(ValueError):
                feedback.submit(EXAMPLE, confirmed=True)
            self.assertEqual(2, client.request.call_count)

    def test_invalid_fields_and_receipts_fail_closed(self):
        for altered in ({"issue": "other-identifier"}, {"recorded": "yesterday"}, {"version": "/home/sample"},
                        {"repeated": "my private free text"}):
            send = mock.Mock()
            with self.assertRaises((ValueError, KeyError)):
                feedback.submit(EXAMPLE._replace(**altered), confirmed=True, transport=send)
            send.assert_not_called()
        for response in ((429, b"{}"), (201, b"invalid"), (201, b"{}"), (201, b" " * 4097),
                         (201, b'{"ok":true,"report_id":"bad"}')):
            with self.assertRaises(ValueError):
                feedback.submit(EXAMPLE, confirmed=True, transport=lambda _body: response)
        timeout = mock.Mock(side_effect=TimeoutError)
        with self.assertRaises(TimeoutError):
            feedback.submit(EXAMPLE, confirmed=True, transport=timeout)
        timeout.assert_called_once()

    def test_private_history_reopens_and_skips_links_corruption_and_bad_permissions(self):
        with tempfile.TemporaryDirectory() as directory:
            store = feedback.Drafts(Path(directory) / "feedback")
            with mock.patch.object(feedback.http.client, "HTTPSConnection") as network:
                cleaned = store.save(EXAMPLE)
                self.assertIn("测试备注", cleaned.note)
                path = store.path / (EXAMPLE.key + ".json")
                self.assertEqual(0o700, stat.S_IMODE(store.path.stat().st_mode))
                self.assertEqual(0o600, stat.S_IMODE(path.stat().st_mode))
                for private in ("demo-only", "hidden", "/home/sample"):
                    self.assertNotIn(private, path.read_text())
                (store.path / ("e" * 32 + ".json")).symlink_to(path)
                (store.path / ("b" * 32 + ".json")).write_text("invalid")
                self.assertEqual([cleaned], store.history())
                store.save(cleaned._replace(receipt=RECEIPT))
                self.assertEqual(RECEIPT, store.history()[0].receipt)
                path.chmod(0o644)
                self.assertFalse(store.history())
                with self.assertRaises(ValueError):
                    store.save(EXAMPLE._replace(key="../invalid"))
                network.assert_not_called()

    def test_bad_version_is_not_collected(self):
        with mock.patch.object(Path, "read_text", return_value="hostname=private"):
            self.assertEqual("unknown", feedback.system_version())
        self.assertLessEqual(len(feedback.scrub_note("x" * 1000)), 500)
        for text in ("口令：示例", "test@example.invalid", "127.0.0.1", "AA:BB:CC:DD:EE:FF",
                     "https://example.invalid/private", "token=example", "BSSID: test"):
            self.assertNotIn(text, feedback.scrub_note(text))


def descendants(widget):
    yield widget
    child = widget.get_first_child()
    while child:
        yield from descendants(child)
        child = child.get_next_sibling()


@unittest.skipUnless(os.environ.get("DISPLAY") and importlib.util.find_spec("gi"),
                     "requires GTK 4 and a disposable Xvfb display")
class FeedbackGtk(unittest.TestCase):
    def test_native_save_preview_cancel_and_confirm(self):
        import gi
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Gtk, Gio, Adw, GLib
        Adw.init()
        app = Adw.Application(flags=Gio.ApplicationFlags.NON_UNIQUE)
        app.register(None)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = feedback.Drafts(Path(tmp.name) / "feedback")
        sent = []

        def fake(body):
            sent.append(body)
            return 201, json.dumps({"ok": True, "report_id": RECEIPT}).encode()

        def wait(predicate):
            deadline = time.monotonic() + 6
            while time.monotonic() < deadline:
                GLib.MainContext.default().iteration(False)
                if predicate():
                    return
                time.sleep(.002)
            self.fail("Feedback GTK state did not update")

        def locate(label):
            return next(item for item in descendants(window)
                        if isinstance(item, Gtk.Button) and any(
                            isinstance(part, Gtk.Label) and part.get_text() == label for part in descendants(item)))

        def click_dialog_button(label):
            wait(lambda: window.get_visible_dialog() is not None
                 and window.get_visible_dialog().get_child().get_mapped())
            panel = window.get_visible_dialog().get_child()
            buttons = [item for item in descendants(panel) if isinstance(item, Gtk.Button)
                       and item.get_label() == label and item.get_sensitive()]
            self.assertEqual(len(buttons), 1)
            buttons[0].emit("clicked")
            wait(lambda: window.get_visible_dialog() is None)

        with mock.patch.object(feedback, "delivery_enabled", return_value=False), \
                mock.patch.object(feedback, "system_version", return_value=EXAMPLE.version), \
                mock.patch.object(feedback.http.client, "HTTPSConnection") as network:
            window = feedback.build_window(app, "E_WIFI_INLINE", store)
            self.addCleanup(window.destroy)
            window.present()
            wait(lambda: window.get_mapped())
            self.assertFalse(locate("发送未启用").get_sensitive())
            for title in ("保存到本机", "发送未启用"):
                action = locate(title)
                wait(lambda: action.get_width() > 0)
                ok, rect = action.compute_bounds(window)
                self.assertTrue(ok and rect.get_y() >= 0)
                self.assertLessEqual(rect.get_y() + rect.get_height(), window.get_height())
            editor = next(item for item in descendants(window) if isinstance(item, Gtk.TextView))
            editor.get_buffer().set_text("在设置里点击无线网络后，密码输入框没有出现。重新扫描后还是一样。")
            evidence = os.environ.get("MING_UI_EVIDENCE_DIR")
            if evidence and shutil.which("import"):
                directory = Path(evidence)
                directory.mkdir(parents=True, exist_ok=True)
                until = time.monotonic() + .6
                wait(lambda: time.monotonic() >= until)
                subprocess.run(["import", "-window", "root", str(directory / "feedback.png")],
                               check=True, timeout=10)
            locate("保存到本机").emit("clicked")
            self.assertEqual(1, len(store.history()))
            locate("查看内容").emit("clicked")
            click_dialog_button("关闭")
            window.destroy()
            window = feedback.build_window(app, "E_WIFI_INLINE", store, transport=fake)
            self.addCleanup(window.destroy)
            window.present()
            wait(lambda: window.get_mapped())
            locate("预览并发送").emit("clicked")
            click_dialog_button("取消")
            self.assertEqual([], sent)
            locate("预览并发送").emit("clicked")
            click_dialog_button("发送报告")
            wait(lambda: any(record.receipt == RECEIPT for record in store.history()))
            self.assertEqual(1, len(sent))
            self.assertFalse(locate("预览并发送").get_sensitive())
            network.assert_not_called()


if __name__ == "__main__":
    unittest.main()
