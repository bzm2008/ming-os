"""Closed vocabulary expansion; no live uploads or actual user data."""
import importlib.util
import json
import os
import tempfile
import time
from pathlib import Path
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("feedback27", ROOT / "assets/ming-feedback27.py")
feedback = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(feedback)
NEW = (
    "E_INSTALL_SUMMARY_STUCK", "E_INSTALL_EXISTING_PARTITION", "E_INSTALL_RESTART_STUCK",
    "E_INSTALL_BOOT_MENU_REQUIRED", "E_INSTALL_INIT_MISSING",
    "E_OTA_AB_STATUS_UNVERIFIED", "E_OTA_DOWNLOAD_FAILED", "E_OTA_SIGNATURE_REJECTED", "E_OTA_STAGE_FAILED",
    "E_FIREWALL_STATUS_UNVERIFIED", "E_FIREWALL_SWITCH_FAILED", "E_SSH_ENABLE_FAILED",
    "E_USB_WIFI_NOT_DETECTED", "E_USB_PRINTER_NOT_DETECTED", "E_USB_DEVICE_NOT_DETECTED",
    "E_ETHERNET_STATUS_MISMATCH", "E_WIFI_BROADCOM_INTERFACE_MISSING",
    "E_WIFI_RFKILL", "E_WIFI_NETWORK_GONE", "E_WIFI_PERMISSION", "E_WIFI_READBACK_PENDING",
    "E_PACKAGE_PENDING",
)
WIRE_FIELDS = {"schema", "summary", "component", "step", "error_code", "version", "recorded_at", "reproduced"}


class FeedbackCategories(unittest.TestCase):
    def test_new_fixed_codes_have_unique_human_steps(self):
        entries = []
        for code in NEW:
            issue = feedback.ISSUES[code]
            self.assertTrue(issue.category and issue.component and issue.step and issue.summary)
            self.assertNotEqual("未指定", issue.step)
            self.assertNotEqual("系统", issue.component)
            entries.append((issue.category, issue.step))
            draft = feedback.new_draft(code)._replace(version="27.0.3")
            report = feedback.payload(draft)
            self.assertEqual(code, report["error_code"])
            self.assertEqual(set(report), WIRE_FIELDS)
        self.assertEqual(len(entries), len(set(entries)))

    def test_every_old_fixed_tuple_is_byte_compatible_and_new_matches_server(self):
        original = json.loads((ROOT / "tests/fixtures/feedback27-original-fields.json").read_text())
        candidate = json.loads((ROOT / "tests/fixtures/feedback2703-expected-fields.json").read_text())
        self.assertEqual(original, candidate[:len(original)])
        fields = ("summary", "component", "step", "error_code")
        actual = [{key: feedback.payload(feedback.new_draft(code))[key] for key in fields}
                  for code in feedback.CODES]
        self.assertEqual(actual, candidate)

    def test_chinese_review_explains_exact_fields_and_generic_warning_without_note(self):
        draft = feedback.new_draft("E_OTA_AB_STATUS_UNVERIFIED")._replace(
            version="27.0.3", recorded="2027-01-02T09:12Z", repeated=True,
            note="私密输入-synthetic-keyword")
        rendered = feedback.review_text(draft)
        for value in ("故障模块", "问题现象", "问题步骤", "错误码", "记录时间", "UTC",
                      "是否可以复现", "已勾选可复现", "Ming OS 27.0.3", "E_OTA_AB_STATUS_UNVERIFIED",
                      "ming.diagnostic.v1"):
            self.assertIn(value, rendered)
        self.assertNotIn(draft.note, rendered)
        self.assertIn("未指定", feedback.review_guidance(draft._replace(issue="manual")))
        self.assertIn("备注", feedback.review_guidance(draft))
        self.assertNotIn(draft.note, feedback.review_guidance(draft))

    def test_feedback_dropdown_has_searchable_fixed_code_labels_and_no_extra_choices(self):
        entries = feedback.choice_labels()
        self.assertEqual(len(feedback.CODES), len(entries))
        for code in NEW:
            self.assertIn("[" + code + "]", entries[feedback.CODES.index(code)])
        self.assertNotIn("E_UNKNOWN_27", "\n".join(entries))
        raw = "E_UNKNOWN_27/private/token=synthetic-secret"
        issue, unknown = feedback.resolve_initial_issue(raw)
        self.assertEqual(("manual", True), (issue, unknown))
        draft = feedback.new_draft(issue)
        self.assertNotIn(raw, str(draft))
        self.assertNotIn("synthetic-secret", feedback.wire_bytes(draft).decode())
        self.assertIsNone(feedback.payload(draft)["error_code"])
        self.assertEqual(("E_WIFI_INLINE", False), feedback.resolve_initial_issue("E_WIFI_INLINE"))
        self.assertEqual(("manual", False), feedback.resolve_initial_issue("manual"))

    def test_unknown_codes_and_notes_never_reach_transport(self):
        transport = Mock(return_value=(201, b'{"ok":true,"report_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}'))
        bad = feedback.new_draft("E_UNKNOWN_27")._replace(note="private-secret")
        with self.assertRaises((ValueError, KeyError)):
            feedback.submit(bad, confirmed=True, transport=transport)
        transport.assert_not_called()
        for code in NEW:
            draft = feedback.new_draft(code)._replace(note="private-secret", version="27.0.3")
            sent = feedback.submit(draft, confirmed=True, transport=transport)
            self.assertEqual("a" * 32, sent.receipt)
            raw = transport.call_args.args[0].decode()
            self.assertNotIn("private-secret", raw)
            self.assertEqual(WIRE_FIELDS, set(json.loads(raw)))

def descendants(widget):
    yield widget
    child = widget.get_first_child()
    while child:
        yield from descendants(child)
        child = child.get_next_sibling()


@unittest.skipUnless(os.environ.get("DISPLAY") and importlib.util.find_spec("gi"),
                     "requires GTK 4 and a disposable Xvfb display")
class FeedbackCategoriesGtk(unittest.TestCase):
    def test_native_new_category_select_preview_cancel_confirm_and_privacy(self):
        import gi
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Adw, Gio, GLib, Gtk
        Adw.init()
        app = Adw.Application(application_id="cn.sca.ming.Feedback.Test2703",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        app.register(None)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = feedback.Drafts(Path(tmp.name)/"feedback")
        sent = []

        def transport(data):
            sent.append(data)
            return 201, b'{"ok":true,"report_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}'

        def wait(predicate):
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                GLib.MainContext.default().iteration(False)
                if predicate():
                    return
                time.sleep(.003)
            self.fail("native feedback state did not update")

        def label_texts(widget):
            return [x.get_text() for x in descendants(widget) if isinstance(x, Gtk.Label)]

        def button(container, title):
            return next(x for x in descendants(container)
                        if isinstance(x, Gtk.Button) and
                        (x.get_label() == title or title in label_texts(x)))

        window = feedback.build_window(app, "E_UNKNOWN/private-token-synthetic", store, transport=transport)
        self.addCleanup(window.destroy)
        window.present()
        wait(window.get_mapped)
        self.assertTrue(any("开发者只会收到通用问题" in x and "未识别到受支持" in x for x in label_texts(window)))
        self.assertFalse(any("private-token-synthetic" in x for x in label_texts(window)))
        drop = next(x for x in descendants(window) if isinstance(x, Gtk.DropDown))
        self.assertTrue(drop.get_enable_search())
        drop.set_selected(feedback.CODES.index("E_OTA_AB_STATUS_UNVERIFIED"))
        wait(lambda: any("A/B" in x for x in label_texts(window)))
        textarea = next(x for x in descendants(window) if isinstance(x, Gtk.TextView))
        textarea.get_buffer().set_text("synthetic private note password=synthetic-secret")
        repeated = next(x for x in descendants(window) if isinstance(x, Gtk.CheckButton))
        repeated.set_active(True)

        def open_preview():
            button(window, "预览并发送").emit("clicked")
            wait(lambda: window.get_visible_dialog() is not None
                 and window.get_visible_dialog().get_child().get_mapped())
            panel = window.get_visible_dialog().get_child()
            texts = label_texts(panel)
            self.assertTrue(any("故障模块：" in x and "E_OTA_AB_STATUS_UNVERIFIED" in x for x in texts))
            self.assertTrue(any("备注只保存在本机" in x for x in texts))
            self.assertFalse(any("synthetic-secret" in x or "synthetic private note" in x for x in texts))
            technical = next(x for x in descendants(panel) if isinstance(x, Gtk.Expander))
            technical.set_expanded(True)
            self.assertTrue(any('"error_code": "E_OTA_AB_STATUS_UNVERIFIED"' in x for x in label_texts(panel)))
            self.assertFalse(any("synthetic-secret" in x for x in label_texts(panel)))
            return panel

        button(open_preview(), "取消").emit("clicked")
        wait(lambda: window.get_visible_dialog() is None)
        self.assertEqual([], sent)
        button(open_preview(), "发送报告").emit("clicked")
        wait(lambda: any(x.receipt == "a" * 32 for x in store.history()))
        self.assertEqual(1, len(sent))
        body = json.loads(sent[0])
        self.assertEqual(body["error_code"], "E_OTA_AB_STATUS_UNVERIFIED")
        self.assertEqual(set(body), WIRE_FIELDS)
        self.assertTrue(body["reproduced"])
        self.assertNotIn("synthetic-secret", sent[0].decode())
        self.assertFalse(button(window, "预览并发送").get_sensitive())


if __name__ == "__main__":
    unittest.main()
