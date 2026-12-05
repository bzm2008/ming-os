"""Export native Office documents and generated PDFs from the same draft."""
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape

from .core import WorkbenchError, normalize


def docx_file(out, title, data):
    from docx import Document
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Pt
    d = Document()
    d.core_properties.title = title
    d.core_properties.language = "zh-CN"
    defaults = d.styles.element.find(qn("w:docDefaults")).find(qn("w:rPrDefault")).find(qn("w:rPr"))
    language = defaults.find(qn("w:lang"))
    if language is None:
        language = OxmlElement("w:lang")
        defaults.append(language)
    language.set(qn("w:val"), "zh-CN")
    language.set(qn("w:eastAsia"), "zh-CN")
    for name in ("Normal", "Title", "Heading 1"):
        style = d.styles[name]
        style.font.name = "Noto Sans CJK SC"
        style.element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), "Noto Sans CJK SC")
    d.styles["Normal"].font.size = Pt(11)
    d.add_heading(title, level=0)
    for block in data["blocks"]:
        if block["style"] == "heading":
            d.add_heading(block["text"], level=1)
        else:
            d.add_paragraph(block["text"])
    d.save(out)


def pptx_file(out, title, data):
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.enum.text import MSO_AUTO_SIZE
    from pptx.oxml.ns import qn as pptx_qn
    from pptx.oxml.xmlchemy import OxmlElement as PptxElement
    from pptx.util import Inches, Pt
    p = Presentation()
    p.core_properties.title = title
    p.core_properties.language = "zh-CN"
    text_style = p._element.find(pptx_qn("p:defaultTextStyle"))
    if text_style is not None:
        default_par = text_style.find(pptx_qn("a:defPPr"))
        if default_par is None:
            default_par = PptxElement("a:defPPr")
            text_style.insert(0, default_par)
        default_run = default_par.find(pptx_qn("a:defRPr"))
        if default_run is None:
            default_run = PptxElement("a:defRPr")
            default_par.append(default_run)
        default_run.set("lang", "zh-CN")
    p.slide_width, p.slide_height = Inches(13.333), Inches(7.5)
    for index, spec in enumerate(data["slides"] or [{"title": "", "bullets": []}], 1):
        s = p.slides.add_slide(p.slide_layouts[6])
        s.background.fill.solid()
        s.background.fill.fore_color.rgb = RGBColor.from_string("F4F8F6")
        accent = s.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(.65), Inches(.65), Inches(.08), Inches(.52))
        accent.fill.solid()
        accent.fill.fore_color.rgb = RGBColor.from_string("15785B")
        accent.line.fill.background()

        def box(text, x, y, w, h, size, bold=False, color="193C32"):
            frame = s.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h)).text_frame
            frame.word_wrap = True
            frame.auto_size = MSO_AUTO_SIZE.TEXT_TO_FIT_SHAPE
            frame.text = text
            for paragraph in frame.paragraphs:
                paragraph.space_after = Pt(8)
                for run in paragraph.runs:
                    run.font.name = "Noto Sans CJK SC"
                    run._r.get_or_add_rPr().set("lang", "zh-CN")
                    run.font.bold = bold
                    run.font.size = Pt(size)
                    run.font.color.rgb = RGBColor.from_string(color)
        box(spec["title"] or title, .83, .6, 11.7, 1.45, 32, True)
        box("\n".join(f"•  {line}" for line in spec["bullets"]), .96, 2.05, 11.25, 4.6,
            17 if len(spec["bullets"]) > 5 else 22)
        box(f"{index:02}", 11.85, 6.85, .7, .35, 11, False, "15785B")
    p.save(out)


def xlsx_file(out, title, data):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    w = Workbook()
    w.properties.title = title
    s = w.active
    s.title = "表格"
    header, rows = data["columns"], data["rows"]
    for j, value in enumerate(header, 1):
        c = s.cell(1, j, value)
        c.data_type = "s"
        c.font = Font(name="Noto Sans CJK SC", bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="196E54")
        c.alignment = Alignment(wrap_text=True, vertical="center")
        s.column_dimensions[get_column_letter(j)].width = 24
    s.row_dimensions[1].height = 27
    for i, row in enumerate(rows, 2):
        for j, value in enumerate(row, 1):
            c = s.cell(i, j, value)
            if isinstance(value, str):
                c.data_type = "s"  # Model/user strings never become live formula expressions.
            if i % 2 == 0:
                c.fill = PatternFill("solid", fgColor="EDF6F2")
    if rows and data["totals"]:
        end = len(rows) + 1
        if 0 not in data["totals"]:
            s.cell(end + 1, 1, "合计").font = Font(bold=True)
        for index in data["totals"]:
            col = get_column_letter(index + 1)
            s.cell(end + 1, index + 1, f"=SUM({col}2:{col}{end})").font = Font(bold=True, color="196E54")
    if header:
        s.freeze_panes = "A2"
        s.auto_filter.ref = f"A1:{get_column_letter(len(header))}{len(rows) + 1}"
    w.save(out)


def pdf_file(out, title, data):
    from reportlab.lib.colors import HexColor
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.platypus import Paragraph, SimpleDocTemplate
    font = "STSong-Light"
    pdfmetrics.registerFont(UnicodeCIDFont(font))
    def style(name, size, leading, after):
        return ParagraphStyle(name, fontName=font, fontSize=size, leading=leading, spaceAfter=after,
                              wordWrap="CJK", textColor=HexColor("#20352F"))
    title_style = style("TitleCN", 24, 34, 18)
    styles = {"heading": style("HeadingCN", 14, 21, 7), "paragraph": style("BodyCN", 11, 18, 9)}
    def safe(text):
        return escape(text).replace("\n", "<br/>") or "&#160;"
    story = [Paragraph(safe(title), title_style)]
    story.extend(Paragraph(safe(b["text"]), styles[b["style"]]) for b in data["blocks"])
    SimpleDocTemplate(out, pagesize=A4, title=title, leftMargin=52, rightMargin=52).build(story)


WRITERS = {"docx": docx_file, "pptx": pptx_file, "xlsx": xlsx_file, "pdf": pdf_file}


def render(record):
    kind = record.get("kind")
    title, data = normalize(kind, record.get("title"), record.get("data"))
    blob = BytesIO()
    try:
        WRITERS[kind](blob, title, data)
    except ModuleNotFoundError as error:
        raise WorkbenchError("缺少导出组件，请参阅 Papyrus 安装说明。") from error
    return blob.getvalue()


def save_new(record, path):
    path = Path(path)
    if path.suffix.lower() != "." + record["kind"]:
        raise WorkbenchError(f'文件名须以 .{record["kind"]} 结尾。')
    payload = render(record)
    # Link hardware-independent local temp on same filesystem; publication never overwrites.
    import os
    import tempfile
    fd, tmp = tempfile.mkstemp(prefix=".papyrus-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.link(tmp, path)
    except FileExistsError as exc:
        raise WorkbenchError("目标文件已存在，请选择其他名称。") from exc
    finally:
        os.unlink(tmp)
    return path
