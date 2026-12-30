import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

APP = Path(__file__).resolve().parents[1] / "apps/papyrus"
sys.path.insert(0, str(APP))
from workbench.core import KINDS, Library, WorkbenchError, as_text, blank, from_text, normalize
from workbench.export import render, save_new
from workbench.__main__ import dispatch, main
from workbench.sca import decide, login_proof


def mock_model(output):
    return Mock(return_value={"choices":[{"message":{"content":json.dumps(output, ensure_ascii=False)}}]})


class LauncherTests(unittest.TestCase):
    def test_shell_load_does_not_preload_document_features(self):
        # Test Python entry-point loading without opening a desktop session.
        script = """
import sys
from types import ModuleType, SimpleNamespace

sys.path.insert(0, sys.argv[1])
gi = ModuleType("gi")
gi.require_version = lambda *_: None
gi.repository = ModuleType("gi.repository")
for name in ("Gio", "GLib", "Pango", "Gdk", "GdkPixbuf"):
    setattr(gi.repository, name, SimpleNamespace())
gi.repository.Gtk = SimpleNamespace(ApplicationWindow=type("ApplicationWindow", (), {}))
sys.modules.update({"gi": gi, "gi.repository": gi.repository})
from workbench import __main__, ui
from workbench.core import Library
from pathlib import Path
assert __main__.dispatch("list", {}, Library(Path(sys.argv[2]))) == []
assert callable(ui.main) and callable(ui.Workbench.file_desk)
unused = {"workbench.documents", "workbench.office", "workbench.readback",
          "workbench.export", "difflib"}
loaded = unused & sys.modules.keys()
assert not loaded, loaded

# The first actual import still loads the reader and reports an error from it,
# rather than failing during startup or silently publishing an invalid draft.
from threading import Event
from unittest.mock import Mock
chosen = Path(sys.argv[2]) / "损坏.docx"
chosen.write_bytes(b"invalid Office contents")
chooser = Mock()
chooser.run.return_value = 1
chooser.get_filename.return_value = str(chosen)
ui.Gtk.FileChooserNative = SimpleNamespace(new=lambda *_: chooser)
ui.Gtk.FileChooserAction = SimpleNamespace(OPEN=0)
ui.Gtk.ResponseType = SimpleNamespace(ACCEPT=1)
ui.Gtk.FileFilter = Mock
ui.GLib.idle_add = lambda function, *args: function(*args)
window = SimpleNamespace(closed=False, import_btn=Mock(), review_document=Mock())
callback, messages = Event(), []
def record_error(parent, title, message):
    messages.append((title, message))
    callback.set()
ui.popup = record_error
ui.Workbench.import_document(window)
assert callback.wait(2), "first import did not return its error"
assert "workbench.readback" in sys.modules
assert messages[0][0] == "无法导入文档" and "无法读取此文件" in messages[0][1]
window.review_document.assert_not_called()
assert chosen.read_bytes() == b"invalid Office contents"
"""
        with tempfile.TemporaryDirectory() as root:
            child = subprocess.run([sys.executable, "-I", "-S", "-c", script, APP, root],
                                   capture_output=True, text=True, timeout=5)
        self.assertEqual(child.returncode, 0, child.stderr)

    def test_only_workbench_claims_the_document_window_class(self):
        for args in ([], ["ui"], ["account"]):
            with self.subTest(args=args):
                repository, ui = Mock(), Mock()
                with patch.dict(sys.modules, {"gi.repository": repository, "workbench.ui": ui}), \
                        patch.object(sys, "argv", ["__main__.py", *args]):
                    main()
                ui.main.assert_called_once_with(account=args == ["account"])
                if args == ["account"]:
                    repository.GLib.set_prgname.assert_not_called()
                else:
                    repository.GLib.set_prgname.assert_called_once_with("papyrus-workbench")


class LibraryTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.lib = Library(root.name)

    def test_four_blank_types_and_search(self):
        for k in KINDS:
            dispatch("create", {"kind": k, "title": f"演示%{k}", "data": blank(k)}, self.lib)
        self.assertEqual(len(dispatch("list", {"query": "%"}, self.lib)), 4)
        self.assertEqual(dispatch("list", {"query": "_"}, self.lib), [])

    def test_kind_and_literal_title_filters_compose_before_limit(self):
        doc = self.lib.create("docx", "A_50%预算", blank("docx"))
        self.lib.create("xlsx", "A_50%预算", blank("xlsx"))
        self.lib.create("docx", "A150%预算", blank("docx"))
        self.assertEqual([d["id"] for d in self.lib.list("a_50%", kind="docx")], [doc["id"]])
        self.assertEqual(len(self.lib.list(kind="xlsx")), 1)
        self.assertEqual(self.lib.list(kind="pdf"), [])
        self.assertEqual(len(dispatch("list", {}, self.lib)), 3)

    def test_proposal_leaves_original_unchanged_and_revisioned(self):
        doc = self.lib.create("pptx", "原始汇报", blank("pptx"))
        response = dispatch("propose", {"id": doc["id"], "revision": 1,
            "title": "建议信息", "data": {"slides":[{"title":"修改后的第三页", "bullets":[]}]}}, self.lib)
        self.assertEqual(self.lib.get(doc["id"]), doc)
        saved = self.lib.apply_proposal(doc["id"], response["id"])
        self.assertEqual((saved["revision"], saved["title"]), (2, "建议信息"))
        self.assertFalse(self.lib.proposals(doc["id"]))

    def test_stale_proposal_and_direct_edits_fail(self):
        doc = self.lib.create("docx", "原稿", blank("docx"))
        draft = self.lib.propose(doc["id"], 1, "建议", blank("docx"))
        self.lib.revise(doc["id"], 1, "用户新版", blank("docx"))
        with self.assertRaises(WorkbenchError):
            self.lib.apply_proposal(doc["id"], draft["id"])
        with self.assertRaises(WorkbenchError):
            self.lib.revise(doc["id"], 1, "旧稿", blank("docx"))
        self.assertEqual(self.lib.get(doc["id"])["title"], "用户新版")

    def test_no_arbitrary_paths(self):
        with self.assertRaises(WorkbenchError):
            dispatch("get", {"id": "../../etc/passwd"}, self.lib)
        with self.assertRaises(WorkbenchError):
            dispatch("create", {"kind":"exe", "title":"未知", "data":{}}, self.lib)

    def test_table_round_trip_and_validation(self):
        source = {"columns":["项目","金额"], "rows":[["活动\t名", 18.5]], "totals":[1]}
        self.assertEqual(source, from_text("xlsx", as_text("xlsx", source), [1]))
        with self.assertRaises(WorkbenchError):
            normalize("xlsx","草稿",{"columns":["一"],"rows":[[float("inf")]],"totals":[0]})
        with self.assertRaises(WorkbenchError):
            normalize("xlsx","草稿",{"columns":["一"],"rows":[[1]],"totals":[9]})

    def test_presentation_text_round_trip(self):
        s = {"slides":[{"title":f"第{i}页","bullets":["说明","下一步"]} for i in range(1, 7)]}
        self.assertEqual(from_text("pptx",as_text("pptx",s)), s)


class ScallionTests(unittest.TestCase):
    def test_explicit_request_uses_main_service_and_returns_typed_draft(self):
        transport = mock_model({"action":"create","kind":"pptx","title":"汇报","data":blank("pptx"),"reply":"好了"})
        z = decide("帮我制作一份汇报 PPT", transport=transport)
        self.assertEqual((z["action"], z["kind"]), ("create","pptx"))
        method, route, payload = transport.call_args.args
        self.assertEqual((method,route,payload["model"]), ("POST","/v1/chat/completions","auto"))
        self.assertNotIn('attached_draft', payload['messages'][-1]['content'])

    def test_informational_and_ambiguous_inputs_do_not_create(self):
        model = mock_model({"action":"create","kind":"pdf","title":"错误操作","data":blank("pdf")})
        for user in ("怎么制作 PDF？","谢谢", "不要生成 PDF"):
            self.assertEqual(decide(user,transport=model)["action"],"reply")

    def test_doc_edit_with_explicit_context_is_proposal(self):
        transport = mock_model({"action":"propose","title":"新标题","data":blank("docx"),"reply":"已提议"})
        doc = {"kind":"docx","title":"敏感文档","data":{"blocks":[{"style":"paragraph","text":"示例材料"}]}}
        self.assertEqual(decide("帮我修改标题", doc, transport=transport)["action"], "propose")
        self.assertIn("示例材料", transport.call_args.args[2]["messages"][-1]["content"])
        self.assertEqual(decide("帮我修改标题", transport=transport)["action"], "reply")

    def test_invalid_model_payload_and_login_origin(self):
        with self.assertRaises(WorkbenchError):
            decide("生成 PDF",transport=mock_model({"action":"create","kind":"cmd","title":"x","data":{}}))
        valid = {"verificationUrl":"https://sca-hub.cn/device/authorize","deviceCode":"device_code",
                 "userCode":"ABCD-1234","interval":5,"expiresIn":600}
        self.assertEqual(login_proof(valid)[2], "ABCD-1234")
        for origin in ("https://sca-hub.cn.invalid/", "http://sca-hub.cn/", "https://sca-hub.cn@elsewhere/"):
            with self.assertRaises(WorkbenchError):
                login_proof(dict(valid,verificationUrl=origin))


@unittest.skipUnless(all(importlib.util.find_spec(x) for x in ("docx","pptx","openpyxl","reportlab","pypdf")),
                     "Install Office/PDF dependencies for round trips")
class NativeFileTests(unittest.TestCase):
    def test_word_and_pdf_readable_with_chinese(self):
        from docx import Document
        from pypdf import PdfReader
        blocks = {"blocks":[{"style":"heading","text":"主题"}, {"style":"paragraph","text":"会议纪要 & 安排"}]}
        word = Document(io.BytesIO(render({"kind":"docx","title":"本周会议","data":blocks})))
        self.assertIn("会议纪要 & 安排", [v.text for v in word.paragraphs])
        pdf = PdfReader(io.BytesIO(render({"kind":"pdf","title":"本周会议","data":blocks})))
        self.assertIn("会议纪要", pdf.pages[0].extract_text())

    def test_spreadsheet_only_curated_formula_is_formula(self):
        from openpyxl import load_workbook
        sheet = load_workbook(io.BytesIO(render({"kind":"xlsx","title":"预算", "data":{
            "columns":["分类","数量"], "rows":[["=UNTRUSTED()", 20], ["办公", 8]],"totals":[1]}}))).active
        self.assertEqual(sheet["A2"].data_type, "s")
        self.assertEqual(sheet["B4"].value, "=SUM(B2:B3)")

    def test_powerpoint_six_slides_and_text(self):
        from pptx import Presentation
        data = {"slides":[{"title":f"第{i}页","bullets":["重点"]} for i in range(1, 7)]}
        ppt = Presentation(io.BytesIO(render({"kind":"pptx","title":"项目汇报","data":data})))
        self.assertEqual(len(ppt.slides), 6)
        self.assertIn("第3页", [s.text for s in ppt.slides[2].shapes if s.has_text_frame])

    def test_export_never_overwrites(self):
        with tempfile.TemporaryDirectory() as r:
            path = Path(r, "新建.docx")
            record = {"kind":"docx","title":"新建","data":blank("docx")}
            save_new(record,path)
            previous = path.read_bytes()
            with self.assertRaises(WorkbenchError):
                save_new(record,path)
            self.assertEqual(path.read_bytes(), previous)
