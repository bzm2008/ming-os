"""Deterministic content, generated locally. No fonts, documents or images from the web."""
from pathlib import Path


def office(out):
    from PIL import Image, ImageDraw
    from docx import Document
    from docx.shared import Inches
    from pptx import Presentation
    import xlsxwriter

    out = Path(out)
    image = out / "mountains.png"
    bitmap = Image.new("RGB", (480, 160), "#d9f5f0")
    draw = ImageDraw.Draw(bitmap)
    draw.ellipse((334, 12, 419, 97), fill="#eca855")
    draw.polygon([(0, 138), (94, 26), (231, 98), (285, 49), (480, 147), (480, 160), (0, 160)],
                 fill="#2b9587")
    bitmap.save(image)

    doc = Document()
    doc.add_heading("青岚流光 · 样本文档", 1)
    doc.add_paragraph("Ming Paper · 中文排版和数据校验").runs[0].bold = True
    doc.add_picture(str(image), width=Inches(3))
    table = doc.add_table(rows=2, cols=2)
    for r, cells in enumerate((("区域", "份数"), ("杭州", "18"))):
        for c, value in enumerate(cells):
            table.cell(r, c).text = value
    doc.add_paragraph("交付审核")
    doc.save(out / "Paper27.docx")

    book = xlsxwriter.Workbook(str(out / "Sheet27.xlsx"))
    sheet = book.add_worksheet("预算")
    book.add_worksheet("复核").write("A1", "核对数据")
    for i, row in enumerate([["活动", "数量"], ["文档", 6], ["演示", 9], ["表格", 3]]):
        sheet.write_row(i, 0, row)
    sheet.set_column(0, 1, 18)
    sheet.autofilter("A1:B4")
    sheet.write_formula("B5", "=SUM(B2:B4)", None, 18)
    chart = book.add_chart({"type": "column"})
    chart.add_series({"categories": ["预算", 1, 0, 3, 0], "values": ["预算", 1, 1, 3, 1]})
    sheet.insert_chart("D3", chart)
    book.close()

    deck = Presentation()
    for title in ("青岚流光 · 进度汇报", "本周计划"):
        slide = deck.slides.add_slide(deck.slide_layouts[5])
        slide.shapes.title.text = title
        slide.shapes.add_picture(str(image), 914400, 1800000, width=6500000)
    deck.save(out / "Slides27.pptx")


def pdf(out):
    from reportlab.pdfgen.canvas import Canvas
    pdf = out / "Pages27.pdf"
    form = out / "Review27.pdf"
    for file in (pdf, form):
        canvas = Canvas(str(file), pagesize=(600, 800))
        canvas.setTitle(file.stem)
        for page in (1, 2):
            canvas.setFont("Helvetica-Bold", 36)
            canvas.drawString(52, 680, "MING OFFICE 27")
            canvas.setFont("Helvetica", 22)
            canvas.drawString(52, 615, f"Review page {page}")
            if file == form and page == 1:
                canvas.acroForm.textfield(name="city", value="Hangzhou", x=52, y=490, width=180)
                canvas.textAnnotation("Local review only", Rect=(300, 560, 322, 582))
                canvas.highlightAnnotation("Review", Rect=(50, 612, 200, 635))
            canvas.showPage()
        canvas.save()
    return pdf, form
