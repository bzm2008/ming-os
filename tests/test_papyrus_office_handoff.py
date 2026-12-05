import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from test_papyrus_workbench import APP
from workbench.core import Library, WorkbenchError, blank
from workbench.office import ENGINES, export_manual, latest_copy, open_manual, open_native, work_copy


class OfficeHandoffTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.lib = Library(self.root / "lib")

    def test_selects_actual_editor_for_each_format(self):
        for kind, flag in {"docx":"--writer","xlsx":"--calc","pptx":"--impress","pdf":"--draw"}.items():
            file = self.root / ("sample." + kind)
            file.write_text("fixture")
            start = Mock()
            open_manual(file, kind, finder=lambda _: "/usr/bin/libreoffice", start=start)
            start.assert_called_once_with(["/usr/bin/libreoffice", flag, str(file)])
        start = Mock()
        with self.assertRaisesRegex(WorkbenchError, "未找到 LibreOffice"):
            open_manual(self.root / "sample.docx", "docx", finder=lambda _: None, start=start)
        start.assert_not_called()

    def test_native_editor_always_receives_chinese_locale(self):
        file = self.root / "预算 表.xlsx"
        file.write_text("fixture")
        finder, start = Mock(return_value="/usr/bin/desktopeditors"), Mock()
        open_native(file, finder=finder, start=start)
        finder.assert_called_once_with("desktopeditors")
        start.assert_called_once_with(["/usr/bin/desktopeditors", "--lang=zh-CN", str(file)])

    def test_reopening_never_overwrites_and_edited_file_is_kept(self):
        draft = self.lib.create("docx", "手动样例", blank("docx"))
        def fake_save(record, path):
            path.write_bytes(b"AI original")
        with patch("workbench.office.save_new", side_effect=fake_save):
            first = work_copy(self.lib, draft)
            first.write_bytes(b"changed in office")
            self.assertEqual(work_copy(self.lib, draft), first)
            self.assertEqual(work_copy(self.lib, draft).read_bytes(), b"changed in office")
            output = self.root / "newfile.docx"
            export_manual(self.lib, draft, output)
            self.assertEqual(output.read_bytes(), b"changed in office")
            with self.assertRaises(WorkbenchError):
                export_manual(self.lib, draft, output)
            second = work_copy(self.lib, draft, new=True)
            self.assertNotEqual(first, second)
            self.assertEqual(latest_copy(self.lib, draft), second)
            self.assertEqual(first.read_bytes(), b"changed in office")

    def test_rejects_symlink_work_copy(self):
        draft = self.lib.create("docx", "草稿", blank("docx"))
        self.assertIsNone(latest_copy(self.lib, draft))
        target = self.root / "existing.docx"
        target.write_bytes(b"keep")
        (self.lib.root/"office-copies"/draft["id"]/"working-r1-1.docx").symlink_to(target)
        with self.assertRaises(WorkbenchError):
            work_copy(self.lib, draft)
        self.assertEqual(target.read_bytes(),b"keep")
