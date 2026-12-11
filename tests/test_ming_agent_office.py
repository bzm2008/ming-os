import json
from pathlib import Path
import subprocess
import sys

import pytest


EXPORTER = Path(__file__).resolve().parents[1] / "apps/ming-agent/office/ming-export.py"
BLOCKS = {"blocks": [{"style": "paragraph", "text": "项目验收 & 进展"}]}
SLIDES = {"slides": [{"title": "验收进展", "bullets": ["资料齐全"]}]}
TABLE = {"columns": ["分类", "金额"], "rows": [["=UNTRUSTED()", 18.5]], "totals": [1]}


def export(target, data):
    payload = json.dumps({"title": "项目验收", "kind": target.suffix[1:], "data": data})
    return subprocess.run([sys.executable, "-I", "-B", EXPORTER, target], input=payload.encode(),
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)


@pytest.mark.parametrize(("kind", "module", "data"), [
    ("pdf", "reportlab", BLOCKS), ("docx", "docx", BLOCKS), ("pptx", "pptx", SLIDES), ("xlsx", "openpyxl", TABLE),
])
def test_creates_readable_native_file_and_never_overwrites(tmp_path, kind, module, data):
    reader = pytest.importorskip(module)
    target = tmp_path / ("成品." + kind)
    result = export(target, data)
    assert result.returncode == 0, (result.stdout, result.stderr)
    original = target.read_bytes()
    assert json.loads(result.stdout) == {"ok": True, "size": len(original)}
    if kind == "pdf":
        pages = pytest.importorskip("pypdf").PdfReader(target).pages
        assert "项目验收 & 进展" in pages[0].extract_text()
    elif kind == "docx":
        assert reader.Document(target).paragraphs[-1].text == "项目验收 & 进展"
    elif kind == "pptx":
        assert reader.Presentation(target).slides[0].shapes.title.text == "验收进展"
    else:
        sheet = reader.load_workbook(target).active
        assert sheet["A2"].data_type == "s"
        assert sheet["B2"].value == 18.5
        assert sheet["B3"].value == "=SUM(B2:B2)"
    assert export(target, data).returncode == 1
    assert target.read_bytes() == original
    assert list(tmp_path.iterdir()) == [target]


def test_rejects_wrong_content_without_leaving_a_file(tmp_path):
    pytest.importorskip("openpyxl")
    result = export(tmp_path / "错误.xlsx", BLOCKS)
    assert result.returncode == 1
    assert not json.loads(result.stdout)["ok"]
    assert not list(tmp_path.iterdir())
