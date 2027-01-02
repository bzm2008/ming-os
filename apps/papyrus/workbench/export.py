"""Export native Office documents and generated PDFs from the same draft."""
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape

from .core import WorkbenchError, normalize


def docx_file(out, title, data):
    from docx import Document
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Mm, Pt, RGBColor
    d = Document()
    section = d.sections[0]
    section.page_width, section.page_height = Mm(210), Mm(297)
    section.left_margin = section.right_margin = Mm(24)
    section.top_margin = section.bottom_margin = Mm(22)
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
    d.styles["Normal"].paragraph_format.line_spacing = 1.4
    d.styles["Normal"].paragraph_format.widow_control = True
    for name, size in (("Title", 24), ("Heading 1", 15)):
        style = d.styles[name]
        style.font.color.rgb = RGBColor.from_string("196E54")
        style.font.size = Pt(size)
        style.paragraph_format.keep_with_next = True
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
    from pptx.enum.text import MSO_AUTO_SIZE, MSO_ANCHOR, PP_ALIGN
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
        s = p.slides.add_slide(p.slide_layouts[5])
        s.background.fill.solid()
        s.background.fill.fore_color.rgb = RGBColor.from_string("F4F8F6")
        accent = s.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(.65), Inches(.65), Inches(.08), Inches(.52))
        accent.fill.solid()
        accent.fill.fore_color.rgb = RGBColor.from_string("15785B")
        accent.line.fill.background()

        def box(shape, text, size, bold=False, color="193C32"):
            frame = shape.text_frame
            frame.vertical_anchor = MSO_ANCHOR.TOP
            frame.word_wrap = True
            frame.auto_size = MSO_AUTO_SIZE.TEXT_TO_FIT_SHAPE
            frame.text = text
            for paragraph in frame.paragraphs:
                paragraph.alignment = PP_ALIGN.LEFT
                paragraph.space_after = Pt(8)
                for run in paragraph.runs:
                    run.font.name = "Noto Sans CJK SC"
                    run.font.bold = bold
                    run.font.size = Pt(size)
                    run.font.color.rgb = RGBColor.from_string(color)
                    props = run._r.get_or_add_rPr()
                    props.set("lang", "zh-CN")
                    east_asian = PptxElement("a:ea")
                    east_asian.set("typeface", "Noto Sans CJK SC")
                    props.append(east_asian)
            return frame

        # A true title placeholder appears in PowerPoint's outline and navigation.
        heading = s.shapes.title
        heading.left, heading.top = Inches(.83), Inches(.6)
        heading.width, heading.height = Inches(11.7), Inches(1.45)
        box(heading, spec["title"] or title, 32, True)
        body = s.shapes.add_textbox(Inches(.96), Inches(2.05), Inches(11.25), Inches(4.6))
        bullets = spec["bullets"]
        frame = box(body, "\n".join(line.replace("\n", "\v") for line in bullets),
                    17 if len(bullets) > 5 else 22)
        for paragraph in frame.paragraphs:
            props = paragraph._p.get_or_add_pPr()
            props.set("marL", str(Inches(.34)))
            props.set("indent", str(-Inches(.34)))
            bullet = PptxElement("a:buChar")
            bullet.set("char", "•")
            props.append(bullet)
        page = s.shapes.add_textbox(Inches(11.85), Inches(6.85), Inches(.7), Inches(.4))
        page.name = "Papyrus slide number"
        box(page, f"{index:02}", 11, False, "15785B")
    p.save(out)


def xlsx_file(out, title, data):
    from math import fsum
    from unicodedata import east_asian_width
    from xlsxwriter import Workbook
    from xlsxwriter.utility import xl_col_to_name

    header, rows = data["columns"], data["rows"]
    with Workbook(out, {"in_memory": True, "strings_to_urls": False, "strings_to_formulas": False}) as w:
        w.set_properties({"title": title})
        s = w.add_worksheet("表格")
        common = {"font_name": "Noto Sans CJK SC", "valign": "vcenter", "text_wrap": True}
        heading = w.add_format(dict(common, bold=True, font_color="#FFFFFF", bg_color="#196E54"))
        stripes = [w.add_format(common), w.add_format(dict(common, bg_color="#EDF6F2"))]
        total = w.add_format(dict(common, bold=True, font_color="#196E54", top=1, top_color="#196E54"))
        s.set_row(0, 27)
        s.set_paper(9)  # A4
        s.fit_to_pages(1, 0)
        s.repeat_rows(0)
        if len(header) > 5:
            s.set_landscape()

        def width(value):
            return max((sum(2 if east_asian_width(c) in "FW" else 1 for c in line)
                        for line in str(value).splitlines()), default=0)

        for j, value in enumerate(header):
            widest = max([width(value) + 5] + [width(row[j]) + 3 for row in rows if j < len(row)])
            s.set_column(j, j, min(48, max(13, widest)))
            s.write_string(0, j, value, heading)
        for i, row in enumerate(rows, 1):
            for j, value in enumerate(row):
                # No automatic URLs, formulas or conversion of numeric-looking strings.
                write = s.write_string if isinstance(value, str) else s.write
                write(i, j, value, stripes[i % 2])
        if rows and data["totals"]:
            end = len(rows) + 1
            if 0 not in data["totals"]:
                s.write_string(end, 0, "合计", total)
            for index in data["totals"]:
                col = xl_col_to_name(index)
                # Excel SUM over a range ignores text, booleans and empty cells.
                cached = fsum(row[index] for row in rows
                              if index < len(row) and type(row[index]) in (int, float))
                s.write_formula(end, index, f"=SUM({col}2:{col}{end})", total, cached)
        if header:
            s.freeze_panes(1, 0)
            s.autofilter(0, 0, len(rows), len(header) - 1)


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
    styles["heading"].keepWithNext = True
    styles["paragraph"].allowOrphans = False
    styles["paragraph"].allowWidows = False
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
