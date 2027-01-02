#!/usr/bin/env python3
"""Build blank, macro-free OOXML templates using the verified Papyrus stack."""
from pathlib import Path
import sys


def generate(destination):
    from docx import Document
    from pptx import Presentation
    from xlsxwriter import Workbook

    destination.mkdir(mode=0o755, parents=True, exist_ok=True)
    with (destination / "blank.docx").open("xb") as output:
        Document().save(output)
    with (destination / "blank.xlsx").open("xb") as output:
        with Workbook(output, {"in_memory": True}) as book:
            book.add_worksheet("工作表1")
    slides = Presentation()
    slides.slides.add_slide(slides.slide_layouts[6])
    with (destination / "blank.pptx").open("xb") as output:
        slides.save(output)


if __name__ == "__main__":
    generate(Path(sys.argv[1]))
