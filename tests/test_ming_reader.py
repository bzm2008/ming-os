"""Offline Ming Reader contracts. Real GTK/Poppler tests live in apps/ming-reader/smoke.sh."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree


SOURCE = Path(__file__).resolve().parents[1] / "apps/ming-reader"


def module(name):
    spec = importlib.util.spec_from_file_location("ming_reader_" + name, SOURCE / (name + ".py"))
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


reader, summary = module("reader"), module("summary")
DIGEST = "3" * 64


class ReaderTests(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name).resolve()
        self.folder = self.root / "data"

    def test_launch_assets(self):
        desktop = (SOURCE / "ming-reader.desktop").read_text()
        self.assertIn("Exec=/usr/local/bin/ming-reader %F\n", desktop)
        self.assertIn("MimeType=application/pdf;", desktop)
        self.assertTrue((SOURCE / "main.py").stat().st_mode & stat.S_IXUSR)
        self.assertTrue((SOURCE / "smoke.sh").stat().st_mode & stat.S_IXUSR)
        ElementTree.parse(SOURCE / "ming-reader.svg")

    def test_snapshot_handles_chinese_spaces_and_local_file_uri(self):
        path = self.root / "山间手记 01 #风.PDF"
        value = b"%PDF-1.7\nexample"
        path.write_bytes(value)
        path.chmod(0o400)
        for argument in str(path), path.as_uri():
            name, digest, data = reader.snapshot(argument)
            self.assertEqual((path.name, hashlib.sha256(value).hexdigest(), value), (name, digest, data))
        self.assertEqual(value, path.read_bytes())
        self.assertFalse(self.folder.exists())

    def test_reject_non_local_links_special_files_and_large_files(self):
        for url in ("file://server/test.pdf", "https://example.invalid/file.pdf", "smb://a/b.pdf",
                    "file:local.pdf", "x.pdf\0.pdf", "", None, "plain.txt"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                reader.snapshot(url)
        source = self.root / "sample.pdf"
        link = self.root / "link.pdf"
        pipe = self.root / "pipe.pdf"
        device = self.root / "directory.pdf"
        source.write_bytes(b"%PDF-1.7")
        link.symlink_to(source)
        os.mkfifo(pipe)
        device.mkdir()
        for path in link, pipe, device:
            with self.subTest(path=path), self.assertRaises(ValueError):
                reader.snapshot(str(path))
        source.write_bytes(b"not a document")
        with self.assertRaises(ValueError):
            reader.snapshot(str(source))
        with source.open("wb") as stream:
            stream.truncate(reader.MAX_PDF + 1)
        with self.assertRaises(ValueError):
            reader.snapshot(str(source))

    def test_page_geometry(self):
        for size in [(0, 100), (float("nan"), 1), (3e6, 5), (-1, 1), (200, float("inf"))]:
            page = type("Page", (), {"get_size": lambda _: size})()
            with self.assertRaises(ValueError):
                reader.page_size(page)

    def notebook(self):
        return reader.Notebook(DIGEST, 8, self.folder)

    def test_persist_edit_delete_undo_without_touching_pdf(self):
        notebook = self.notebook()
        self.assertFalse(self.folder.exists())
        notebook.change(2, "山间手记")
        self.assertEqual(0o700, stat.S_IMODE(self.folder.stat().st_mode))
        self.assertEqual(0o600, stat.S_IMODE(notebook.path.stat().st_mode))
        self.assertEqual({2: "山间手记"}, self.notebook().notes)
        notebook.change(2, "其他内容")
        self.assertEqual(2, notebook.revert())
        self.assertIsNone(notebook.revert())
        self.assertEqual({2: "山间手记"}, self.notebook().notes)
        notebook.change(2, None)
        self.assertFalse(notebook.path.exists())
        notebook.revert()
        notebook.change(7, "第二条")
        self.assertEqual({2: "山间手记", 7: "第二条"}, self.notebook().notes)
        self.assertFalse(reader.Notebook("1" * 64, 8, self.folder).notes)

    def test_stale_windows_cannot_overwrite_or_revert_newer_changes(self):
        a, b = self.notebook(), self.notebook()
        a.change(2, "甲")
        with self.assertRaises(ValueError):
            b.change(2, "乙")
        self.notebook().change(3, "丙")
        with self.assertRaises(ValueError):
            a.revert()
        self.assertEqual({2: "甲", 3: "丙"}, self.notebook().notes)

    def test_validation_and_disk_failure_do_not_lose_previous_note(self):
        book = self.notebook()
        book.change(1, "原批注")
        before = book.path.read_bytes()
        for page, note in [(True, "x"), (0, "a"), (9, "b"), (1, " \n"), (1, "\0"),
                           (1, "x" * (reader.NOTE_LENGTH + 1)), (1, "\ud800")]:
            with self.subTest(page=page), self.assertRaises(ValueError):
                book.change(page, note)
        with patch.object(reader.os, "replace", side_effect=OSError), self.assertRaises(OSError):
            book.change(1, "失败的修改")
        self.assertEqual([book.path], list(self.folder.iterdir()))
        self.assertEqual(before, book.path.read_bytes())
        self.assertEqual({1: "原批注"}, book.notes)

    def test_private_store_rejects_corrupt_data_and_aliases(self):
        book = self.notebook()
        book.change(1, "本机注释")
        for raw in (b"bogus", b"[]", b'{"09":"value"}', b'{"1":" "}', b'{"5":null}'):
            book.path.write_bytes(raw)
            with self.assertRaises(ValueError):
                self.notebook()
            self.assertEqual(raw, book.path.read_bytes())
        original = self.root / "original"
        book.path.rename(original)
        book.path.symlink_to(original)
        with self.assertRaises(ValueError):
            self.notebook()
        with self.assertRaises(ValueError):
            book.change(1, "拒绝修改")
        self.assertEqual(raw, original.read_bytes())
        self.folder.chmod(0o755)
        with self.assertRaises(ValueError):
            self.notebook()


class Broker:
    class AccountError(Exception):
        pass

    def __init__(self):
        self.calls = []
        self.state = {"loggedIn": True, "revision": "a" * 64, "username": "reader"}
        self.answer = "摘要"

    def session(self):
        return dict(self.state)

    def _request(self, method, endpoint, body, **options):
        self.calls.append((method, endpoint, body, options))
        return {"choices": [{"message": {"content": self.answer}}]}


class ReaderSummaryTests(unittest.TestCase):
    def test_exact_preview_and_broker_binding(self):
        broker = Broker()
        selected = '甲\n"乙"\u202e\u200b😀'
        preview = summary.preview(selected)
        self.assertNotIn("\u202e", preview)
        self.assertNotIn("\u200b", preview)
        payload = json.loads(preview)
        self.assertEqual(selected, payload["messages"][-1]["content"])
        self.assertEqual({"messages", "stream", "max_tokens", "model"}, set(payload))
        self.assertEqual([], broker.calls)
        account = summary.account(broker)
        self.assertEqual("摘要", summary.request(preview, account["revision"], broker))
        self.assertEqual([("POST", "/v1/chat/completions", payload,
                           {"app": "ming-reader", "revision": "a" * 64, "timeout": 70})], broker.calls)

    def test_empty_excessive_or_modified_previews_are_rejected(self):
        for selection in ["", "   ", "\0", "字" * 6001, "\ud800"]:
            with self.assertRaises(ValueError):
                summary.preview(selection)
        broker = Broker()
        preview = summary.preview("片段")
        with self.assertRaises(Broker.AccountError):
            summary.request(preview.replace('"auto"', '"custom"'), "a" * 64, broker)
        self.assertFalse(broker.calls)

    def test_account_switch_logout_or_missing_revision_blocks_send(self):
        broker = Broker()
        preview = summary.preview("片段")
        for state in ({"loggedIn": False}, {"loggedIn": True}, {"loggedIn": True, "revision": "b" * 64}):
            broker.state = state
            with self.assertRaises(Broker.AccountError):
                summary.request(preview, "a" * 64, broker)
        self.assertFalse(broker.calls)

    def test_discard_late_answer_after_an_account_change(self):
        broker = Broker()
        request = broker._request

        def switching(*args, **options):
            result = request(*args, **options)
            broker.state["revision"] = "b" * 64
            return result

        broker._request = switching
        with self.assertRaises(Broker.AccountError):
            summary.request(summary.preview("合成选段"), "a" * 64, broker)
        self.assertEqual(len(broker.calls), 1)

    def test_bad_service_response_cannot_be_saved_as_summary(self):
        broker = Broker()
        for result in (None, [], " ", "\x00", "x" * 32001):
            broker.answer = result
            with self.assertRaises(ValueError):
                summary.request(summary.preview("片段"), "a" * 64, broker)
