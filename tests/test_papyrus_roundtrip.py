"""Offline export → independent reader → new draft → export; no live profile or GUI."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps/papyrus"))
from workbench.core import Library, WorkbenchError, as_text, from_text
from workbench.export import save_new
from workbench.readback import MAX_FILE, read_document


TEXT = {"blocks": [{"style": "heading", "text": "行动计划"},
                   {"style": "paragraph", "text": "按期交付 & 复核 <A>"}]}
TABLE = {"columns": ["项目", "费用", "标识"], "totals": [1],
         "rows": [["=SUM(A1:A2)", 10.5, "123"], ["https://example.org/", 2, True],
                  ["打样", False, None], ["印刷", "12", "0012"]]}
DECK = {"slides": [{"title": "年度回顾", "bullets": ["摘要", "要点\n第二行"]},
                   {"title": "下一步", "bullets": ["验收"]}]}


@pytest.mark.parametrize(("kind", "libraries", "data"), [
    ("docx", ["docx"], TEXT), ("xlsx", ["openpyxl", "xlsxwriter"], TABLE),
    ("pptx", ["pptx"], DECK), ("pdf", ["reportlab", "pypdf"], TEXT),
])
def test_offline_roundtrip(tmp_path, kind, libraries, data):
    for module in libraries:
        pytest.importorskip(module)
    library = Library(tmp_path / "private")
    original = library.create(kind, "月度汇报", data)
    path = save_new(original, tmp_path / f"报告.{kind}")
    before = path.read_bytes()
    if kind == "xlsx":
        import openpyxl
        sheet = openpyxl.load_workbook(path).active
        assert sheet["B6"].value == "=SUM(B2:B5)"
        assert openpyxl.load_workbook(path, data_only=True).active["B6"].value == 12.5
        assert sheet["A2"].data_type == "s" and sheet["A3"].hyperlink is None
        assert sheet.print_title_rows and sheet.freeze_panes == "A2"
    if kind == "pptx":
        from pptx import Presentation
        first = Presentation(path).slides[0]
        assert first.shapes.title.text == "年度回顾"
        assert any("a:buChar" in shape.element.xml for shape in first.shapes)
    if kind == "docx":
        from docx import Document
        document = Document(path)
        assert document.paragraphs[1].style.name == "Heading 1"
        assert round(document.sections[0].page_width.mm) == 210
    if kind == "pdf":
        from pypdf import PdfReader
        assert "按期交付 & 复核 <A>" in PdfReader(path).pages[0].extract_text()
    preview = read_document(path)
    assert len(library.list()) == 1
    assert (preview["kind"], preview["title"]) == (kind, original["title"])
    if kind == "pdf":
        assert [b["text"] for b in preview["data"]["blocks"]] == [b["text"] for b in TEXT["blocks"]]
    else:
        assert preview["data"] == data
    new = library.create(**preview)
    assert new["id"] != original["id"]
    assert read_document(save_new(new, tmp_path / f"新草稿.{kind}")) == preview
    with pytest.raises(WorkbenchError):
        save_new(new, path)
    assert path.read_bytes() == before and library.get(original["id"]) == original


def test_excel_import_preserves_unedited_cell_types_and_literal_formulas(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    pytest.importorskip("xlsxwriter")
    book = openpyxl.Workbook()
    book.active.append(["编号", "启用", "数据", "备注"])
    book.active.append(["123", True, "=A1+1", "初稿"])
    book.active.append(["编号", False, "=SUM(C2:C2)", "原表数据"])
    path = tmp_path / "源表.XLSX"
    book.save(path)
    preview = read_document(path)
    data = preview["data"]
    assert data["totals"] == []
    edited = as_text("xlsx", data).replace("初稿", "定稿")
    preview["data"] = from_text("xlsx", edited, previous=data)
    result = openpyxl.load_workbook(save_new(preview, tmp_path / "副本.xlsx")).active
    assert [c.value for c in result[2]] == ["123", True, "=A1+1", "定稿"]
    assert result["C2"].data_type == result["C3"].data_type == "s"


def test_no_partial_import_for_wide_or_multi_sheet_workbooks(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    book = openpyxl.Workbook()
    path = tmp_path / "表格.xlsx"
    book.active["AZ2"] = "不能丢弃"
    book.save(path)
    with pytest.raises(WorkbenchError, match="24 列"):
        read_document(path)
    book.create_sheet()
    book.save(path)
    with pytest.raises(WorkbenchError, match="单张工作表"):
        read_document(path)


def test_reject_unsupported_invalid_large_and_linked_files(tmp_path):
    path = tmp_path / "损坏.docx"
    path.write_bytes(b"not an OOXML file")
    link = tmp_path / "链接.docx"
    link.symlink_to(path)
    with pytest.raises(OSError):
        read_document(link)
    with pytest.raises(WorkbenchError):
        read_document(tmp_path / "文档.docm")
    with pytest.raises(WorkbenchError, match="无法读取"):
        read_document(path)
    with path.open("ab") as stream:
        stream.truncate(MAX_FILE + 1)
    with pytest.raises(WorkbenchError, match="16 MB"):
        read_document(path)


def test_external_word_table_stays_between_paragraphs(tmp_path):
    docx = pytest.importorskip("docx")
    original = docx.Document()
    original.add_heading("清单", level=1)
    table = original.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "纸张"
    table.cell(0, 1).text = "10"
    original.add_paragraph("结束")
    source = tmp_path / "外部清单.docx"
    original.save(source)
    preview = read_document(source)
    assert preview["title"] == source.stem
    assert preview["data"]["blocks"] == [
        {"style": "heading", "text": "清单"},
        {"style": "paragraph", "text": "纸张\t10"},
        {"style": "paragraph", "text": "结束"},
    ]


def test_multipage_pdf_reads_every_page_in_order(tmp_path):
    pytest.importorskip("reportlab")
    pypdf = pytest.importorskip("pypdf")
    blocks = [{"style": "paragraph", "text": f"第 {i} 段 & 第一季度收支。"} for i in range(1, 101)]
    path = save_new({"kind": "pdf", "title": "多页文本", "data": {"blocks": blocks}},
                    tmp_path / "多页.pdf")
    assert len(pypdf.PdfReader(path).pages) >= 2
    assert read_document(path)["data"]["blocks"] == blocks
