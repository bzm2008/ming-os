"""Read a user-selected local file into a preview. Never write to the source."""
from datetime import date, time, timedelta
from io import BytesIO
import os
from pathlib import Path
import stat
from zipfile import ZipFile

from .core import KINDS, LIMIT, TITLE, WorkbenchError, normalize

MAX_FILE = 16 * 1024 * 1024
MAX_EXPANDED = 48 * 1024 * 1024


def _docx(stream):
    from docx import Document
    from docx.oxml.ns import qn
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    document = Document(stream)
    title = document.core_properties.title
    blocks = []
    # Preserve the order of paragraphs and tables, including text in hyperlinks.
    for position, item in enumerate(document.element.body):
        if item.tag == qn("w:p"):
            para = Paragraph(item, document)
            name = para.style.name if para.style else ""
            text = para.text
            if position == 0 and name == "Title" and text.strip() and len(text) <= TITLE:
                title = text
                continue
            style = "heading" if name.startswith("Heading") or name == "Title" else "paragraph"
            blocks.append({"style": style, "text": text})
        elif item.tag == qn("w:tbl"):
            for row in Table(item, document).rows:
                if len(blocks) >= 300:
                    raise WorkbenchError("正文超过 300 段，请拆分后再导入。")
                blocks.append({"style": "paragraph", "text": "\t".join(c.text for c in row.cells)})
        if len(blocks) > 300:
            raise WorkbenchError("正文超过 300 段，请拆分后再导入。")
    return title, {"blocks": blocks}


def _xlsx(stream):
    from openpyxl import load_workbook
    from openpyxl.utils import get_column_letter

    book = load_workbook(stream, read_only=True, keep_links=False, data_only=False)
    try:
        if len(book.sheetnames) != 1 or not book.worksheets:
            raise WorkbenchError("仅支持单张工作表，请把需要的工作表单独另存为 XLSX。")
        sheet = book.worksheets[0]
        if sheet.sheet_state != "visible":
            raise WorkbenchError("无法导入隐藏工作表。")
        rows = []
        formulas = set()
        # Do not trust cached worksheet dimensions. Never truncate sparse rows to the first 24 cells.
        sheet.reset_dimensions()
        for n, cells in enumerate(sheet.iter_rows(), 1):
            if n > 602:
                raise WorkbenchError("表格超过 600 行数据，请拆分后再导入。")
            row = []
            for j, cell in enumerate(cells):
                value = cell.value
                if cell.data_type == "f":
                    if not isinstance(value, str):
                        raise WorkbenchError("不支持数组或特殊公式，请另存为值后再导入。")
                    formulas.add((n, j))
                if isinstance(value, (date, time, timedelta)):
                    value = str(value)
                row.append(value)
            if len(row) > 24:
                raise WorkbenchError("表格超过 24 列，请拆分后再导入。")
            rows.append(row)
        width = max(map(len, rows), default=0)
        header = rows.pop(0) if rows else []
        columns = [str(x) if x is not None else "" for x in header + [None] * (width - len(header))]
        totals = []
        # Only an entire matching footer of active, same-column SUMs can become a
        # generated total. Literal "=SUM(...)" strings and all other formulas stay text.
        if len(rows) >= 2:
            footer = rows[-1]
            for j, value in enumerate(footer):
                col = get_column_letter(j + 1)
                if (len(rows) + 1, j) in formulas and value == f"=SUM({col}2:{col}{len(rows)})":
                    totals.append(j)
                elif value is not None and not (j == 0 and value == "合计"):
                    totals = []
                    break
            if totals and (0 in totals or footer[0] == "合计"):
                rows.pop()
            else:
                totals = []
        return book.properties.title, {"columns": columns, "rows": rows, "totals": totals}
    finally:
        book.close()


def _pptx(stream):
    from pptx import Presentation

    deck = Presentation(stream)
    if len(deck.slides) > 30:
        raise WorkbenchError("演示超过 30 页，请拆分后再导入。")
    slides = []
    for index, slide in enumerate(deck.slides, 1):
        heading = slide.shapes.title
        title = heading.text.replace("\v", "\n") if heading is not None else ""
        bullets = []
        for shape in slide.shapes:
            if heading is not None and shape.shape_id == heading.shape_id:
                continue
            if not shape.has_text_frame or not shape.text:
                continue
            if shape.name == "Papyrus slide number" and shape.text == f"{index:02}":
                continue
            bullets.extend(p.text.replace("\v", "\n") for p in shape.text_frame.paragraphs)
        if heading is None and bullets:
            title = bullets.pop(0)
        slides.append({"title": title, "bullets": bullets})
    return deck.core_properties.title, {"slides": slides}


def _pdf(stream):
    from pypdf import PdfReader

    reader = PdfReader(stream)
    if reader.is_encrypted:
        raise WorkbenchError("请先将 PDF 另存为未加密文件。")
    if len(reader.pages) > 80:
        raise WorkbenchError("PDF 超过 80 页，请先拆分。")
    title = reader.metadata.title if reader.metadata else None
    blocks = []
    remaining = LIMIT
    for page in reader.pages:
        text = page.extract_text()
        remaining -= len(text)
        if remaining < 0:
            raise WorkbenchError("PDF 正文过长，请先拆分。")
        for line in text.splitlines():
            if line.strip():
                if len(blocks) >= 301:
                    raise WorkbenchError("PDF 正文超过 300 段，请拆分后再导入。")
                blocks.append({"style": "paragraph", "text": line})
    if not blocks:
        raise WorkbenchError("PDF 没有可提取的文字，暂不支持扫描件识别。")
    if blocks[0]["text"] == title:
        blocks.pop(0)
    return title, {"blocks": blocks}


def read_document(path):
    path = Path(path)
    kind = path.suffix[1:].lower()
    if kind not in KINDS:
        raise WorkbenchError("请选择 DOCX、XLSX、PPTX 或 PDF 文件。")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as src:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_FILE:
            raise WorkbenchError("请选择不超过 16 MB 的非空本地普通文件。")
        payload = src.read(MAX_FILE + 1)
        if len(payload) != info.st_size or os.fstat(fd).st_mtime_ns != info.st_mtime_ns:
            raise WorkbenchError("文件正在保存，请稍后重试。")
    try:
        stream = BytesIO(payload)
        if kind != "pdf":
            with ZipFile(stream) as archive:
                parts = archive.infolist()
                if len(parts) > 2048 or sum(p.file_size for p in parts) > MAX_EXPANDED:
                    raise WorkbenchError("Office 文件展开后过大，请拆分后再导入。")
                if any(p.flag_bits & 1 or p.filename.lower().endswith("vbaproject.bin") for p in parts):
                    raise WorkbenchError("暂不支持带宏或加密的文档。")
            stream.seek(0)
        title, data = {"docx": _docx, "xlsx": _xlsx, "pptx": _pptx, "pdf": _pdf}[kind](stream)
        title = " ".join((title or path.stem).splitlines()).strip() or "导入文档"
        title, data = normalize(kind, title[:TITLE], data)
        return {"kind": kind, "title": title, "data": data}
    except WorkbenchError:
        raise
    except ModuleNotFoundError as exc:
        raise WorkbenchError("缺少文档读取组件，请参阅 Papyrus 安装说明。") from exc
    except Exception as exc:
        raise WorkbenchError("无法读取此文件，请检查格式、加密状态和文件完整性。") from exc
