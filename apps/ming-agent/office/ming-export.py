"""Create native office files from the assistant's structured content."""
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
from xml.sax.saxutils import escape

sys.path.insert(0, str(Path(__file__).resolve().parent / "vendor"))


def text(value, limit):
    if not isinstance(value, str) or len(value) > limit or re.search(r"[\x00-\x08\x0b-\x1f\x7f\ud800-\udfff]", value):
        raise ValueError("文档文本无效或过长。")
    return value


def entries(value, limit):
    if not isinstance(value, list) or len(value) > limit:
        raise ValueError("文档字段缺失或条目数超出限制。")
    return value


def document_blocks(data):
    for block in entries(data.get("blocks"), 300):
        if not isinstance(block, dict) or block.get("style") not in ("heading", "paragraph"):
            raise ValueError("请使用 heading 或 paragraph 段落。")
        yield block["style"], text(block.get("text"), 2500)


def write_pdf(output, title, data):
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.platypus import Paragraph, SimpleDocTemplate

    font = "STSong-Light"
    pdfmetrics.registerFont(UnicodeCIDFont(font))

    def paragraph(content, size):
        style = ParagraphStyle("Ming", fontName=font, fontSize=size, leading=size * 1.5,
                               spaceAfter=size * 0.7, wordWrap="CJK")
        return Paragraph(escape(content).replace("\n", "<br/>") or "&#160;", style)

    story = [paragraph(title, 24)]
    story.extend(paragraph(content, 15 if style == "heading" else 11) for style, content in document_blocks(data))
    SimpleDocTemplate(output, pagesize=A4, title=title).build(story)


def write_docx(output, title, data):
    from docx import Document
    from docx.oxml.ns import qn

    document = Document()
    document.core_properties.title = title
    for name in ("Normal", "Title", "Heading 1"):
        style = document.styles[name]
        style.font.name = "Noto Sans CJK SC"
        style.element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), "Noto Sans CJK SC")
    document.add_heading(title, 0)
    for style, content in document_blocks(data):
        if style == "heading":
            document.add_heading(content, 1)
        else:
            document.add_paragraph(content)
    document.save(output)


def write_pptx(output, title, data):
    from pptx import Presentation
    from pptx.enum.text import MSO_AUTO_SIZE
    from pptx.util import Inches, Pt

    presentation = Presentation()
    presentation.core_properties.title = title
    presentation.slide_width = Inches(13.333)
    presentation.slide_height = Inches(7.5)
    slides = entries(data.get("slides"), 30)
    if not slides:
        raise ValueError("演示文稿至少需要一页。")
    for page in slides:
        if not isinstance(page, dict):
            raise ValueError("幻灯片格式无效。")
        slide = presentation.slides.add_slide(presentation.slide_layouts[5])
        slide.shapes.title.text = text(page.get("title", ""), 100).strip() or title
        frame = slide.shapes.add_textbox(Inches(.85), Inches(1.75), Inches(11.7), Inches(5.1)).text_frame
        frame.word_wrap = True
        frame.auto_size = MSO_AUTO_SIZE.TEXT_TO_FIT_SHAPE
        bullets = entries(page.get("bullets", []), 8)
        frame.text = "\n".join("• " + text(item, 160) for item in bullets)
        for paragraph in frame.paragraphs:
            paragraph.space_after = Pt(12)
            paragraph.font.name = "Noto Sans CJK SC"
            paragraph.font.size = Pt(21)
    presentation.save(output)


def write_xlsx(output, title, data):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    columns = [text(value, 120) for value in entries(data.get("columns"), 24)]
    if not columns:
        raise ValueError("表格至少需要一列。")
    rows = entries(data.get("rows"), 600)
    totals = entries(data.get("totals", []), len(columns))
    if any(type(index) is not int or not 0 <= index < len(columns) for index in totals):
        raise ValueError("合计列超出范围。")
    book = Workbook()
    book.properties.title = title
    sheet = book.active
    sheet.title = "数据"
    for column, label in enumerate(columns, 1):
        cell = sheet.cell(1, column, label)
        cell.data_type = "s"
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="365D50")
        sheet.column_dimensions[get_column_letter(column)].width = 22
    for row, values in enumerate(rows, 2):
        for column, value in enumerate(entries(values, len(columns)), 1):
            if isinstance(value, str):
                sheet.cell(row, column, text(value, 350)).data_type = "s"
            elif value is None or type(value) is bool or (type(value) in (int, float) and
                                                          -1e14 <= value <= 1e14 and math.isfinite(value)):
                sheet.cell(row, column, value)
            else:
                raise ValueError("表格仅接受文本、数字、布尔值和空白。")
    if rows:
        for index in sorted(set(totals)):
            letter = get_column_letter(index + 1)
            sheet.cell(len(rows) + 2, index + 1, f"=SUM({letter}2:{letter}{len(rows) + 1})").font = Font(bold=True)
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = f"A1:{get_column_letter(len(columns))}{len(rows) + 1}"
    book.save(output)


WRITERS = {"pdf": write_pdf, "docx": write_docx, "pptx": write_pptx, "xlsx": write_xlsx}


def main():
    temp = None
    try:
        raw = sys.stdin.buffer.read(240_001)
        if len(raw) > 240_000:
            raise ValueError("文档请求过大。")
        record = json.loads(raw)
        if not isinstance(record, dict) or not isinstance(record.get("kind"), str) or record["kind"] not in WRITERS:
            raise ValueError("请选择 PDF、Word、PowerPoint 或 Excel。")
        kind = record["kind"]
        title = text(record.get("title"), 100).strip()
        data = record.get("data")
        target = Path(sys.argv[1])
        if not title or not isinstance(data, dict) or target.suffix != "." + kind:
            raise ValueError("文档名称、内容或文件扩展名无效。")
        with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".ming-office-", delete=False) as stream:
            temp = stream.name
            WRITERS[kind](stream, title, data)
            stream.flush()
            os.fsync(stream.fileno())
            size = stream.tell()
        os.link(temp, target)
        print(json.dumps({"ok": True, "size": size}))
        return 0
    except (ValueError, OSError, ImportError) as error:
        message = "文档生成组件缺失。" if isinstance(error, ImportError) else str(error)[:350]
        print(json.dumps({"ok": False, "error": message}, ensure_ascii=False))
        return 1
    finally:
        if temp:
            os.unlink(temp)


if __name__ == "__main__":
    sys.exit(main())
