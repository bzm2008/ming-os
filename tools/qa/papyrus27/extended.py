"""Supplemental disposable office tests. The normal six-format probe is independent.

Run with the environment of papyrus27/run: a fresh temporary HOME, non-root
user, private Xvfb/session bus, a random local UNO pipe and no network.
"""
from decimal import Decimal
import hashlib
from pathlib import Path
import posixpath
import re
import subprocess
import time
import traceback
import uuid
import xml.etree.ElementTree as ET
import zipfile

import probe as qa
import uno

from fixtures import office
from workbench import documents as files

ROOT, OUT = qa.ROOT, qa.OUT
REPORT = qa.REPORT
REPORT["suite"] = "papyrus-extended-27"
REPORT["not_tested"] = [
    "exhaustive third-party file fidelity", "physical printer", "physical hardware",
    "interactive keyboard and IME", "advanced chart variants", "animations and masters",
    "interactive Okular", "real Scallion",
    "ODP theme switching or subsequent ODP-to-PPTX conversion",
]


def require(condition, detail):
    if not condition:
        raise AssertionError(detail)


def step(case, name, result):
    case["checks"][name] = result
    qa.checkpoint()


def page_style(doc):
    cursor = doc.CurrentController.getViewCursor()
    cursor.gotoStart(False)
    return doc.StyleFamilies.getByName("PageStyles").getByName(cursor.PageStyleName)


def append_paragraph(doc, style, text="", new_page=False):
    cursor = doc.Text.createTextCursor()
    cursor.gotoEnd(False)
    doc.Text.insertControlCharacter(
        cursor, uno.getConstantByName("com.sun.star.text.ControlCharacter.PARAGRAPH_BREAK"), False
    )
    cursor.gotoEnd(False)
    cursor.ParaStyleName = style
    if new_page:
        cursor.BreakType = uno.Enum("com.sun.star.style.BreakType", "PAGE_BEFORE")
    if text:
        doc.Text.insertString(cursor, text, False)
    cursor.gotoEnd(False)
    return cursor


def index_text(index):
    return index.getAnchor().getString()


def writer_edit(doc, case):
    # Group one actual Writer insertion, then invoke its own undo and redo manager.
    manager = doc.getUndoManager()
    manager.enterUndoContext("Ming QA insertion")
    try:
        cursor = doc.Text.createTextCursor()
        cursor.gotoStart(False)
        cursor.String = "MingUndoToken "
    finally:
        manager.leaveUndoContext()
    require("MingUndoToken" in doc.Text.String and manager.isUndoPossible(), "insertion/undo unavailable")
    manager.undo()
    require("MingUndoToken" not in doc.Text.String and manager.isRedoPossible(), "undo did not restore text")
    manager.redo()
    require("MingUndoToken" in doc.Text.String, "redo did not reapply insertion")
    manager.undo()
    require("MingUndoToken" not in doc.Text.String, "second undo left temporary text")
    step(case, "undo_redo", ["insert", "undo", "redo", "undo"])

    append_paragraph(doc, "Heading 1", "MingAtlasDraft")
    append_paragraph(doc, "Standard", "Ming body one")
    append_paragraph(doc, "Heading 2", "MingAtlasDetail", new_page=True)
    append_paragraph(doc, "Standard", "Ming body two")

    style = page_style(doc)
    style.HeaderIsOn = True
    style.FooterIsOn = True
    for name in ("HeaderIsShared", "FooterIsShared", "FirstIsShared"):
        if style.getPropertySetInfo().hasPropertyByName(name):
            style.setPropertyValue(name, True)
    style.HeaderText.String = "MingQAHeader"
    footer = style.FooterText
    footer.String = "Ming Page "
    cursor = footer.createTextCursor()
    cursor.gotoEnd(False)
    number = doc.createInstance("com.sun.star.text.TextField.PageNumber")
    number.NumberingType = uno.getConstantByName("com.sun.star.style.NumberingType.ARABIC")
    footer.insertTextContent(cursor, number, False)

    cursor = append_paragraph(doc, "Standard", new_page=True)
    index = doc.createInstance("com.sun.star.text.ContentIndex")
    index.CreateFromOutline = True
    index.Level = 2
    index.Title = "Ming QA Contents"
    doc.Text.insertTextContent(cursor, index, False)
    index.update()
    before = index_text(index)
    require("MingAtlasDraft" in before and "MingAtlasDetail" in before, "initial automatic index entries absent")
    descriptor = doc.createSearchDescriptor()
    descriptor.SearchString = "MingAtlasDraft"
    heading = doc.findFirst(descriptor)
    require(heading is not None, "cannot locate original heading")
    heading.String = "MingAtlasFinal"
    index.update()
    after = index_text(index)
    require("MingAtlasFinal" in after and "MingAtlasDraft" not in after and "MingAtlasDetail" in after,
            "automatic table of contents did not reflect heading change")
    step(case, "index_updated", ["MingAtlasDraft", "MingAtlasFinal", "MingAtlasDetail"])


def writer_verify(doc):
    paragraphs = doc.Text.createEnumeration()
    styles = {}
    while paragraphs.hasMoreElements():
        paragraph = paragraphs.nextElement()
        if paragraph.supportsService("com.sun.star.text.Paragraph"):
            text = paragraph.String.strip()
            if text in ("MingAtlasFinal", "MingAtlasDetail"):
                styles[text] = paragraph.ParaStyleName
    require(styles == {"MingAtlasFinal": "Heading 1", "MingAtlasDetail": "Heading 2"}, "heading styles after reopen")
    indexes = doc.getDocumentIndexes()
    require(indexes.getCount() == 1, "reopened automatic index count")
    index = indexes.getByIndex(0)
    require(index.supportsService("com.sun.star.text.ContentIndex"), "reopened index is not automatic content index")
    require(all(token in index_text(index) for token in ("MingAtlasFinal", "MingAtlasDetail")), "reopened index entries")
    require("MingAtlasDraft" not in index_text(index), "stale heading in reopened index")
    style = page_style(doc)
    require(style.HeaderIsOn and style.FooterIsOn and "MingQAHeader" in style.HeaderText.String,
            "reopened page header/footer")
    require("Ming Page" in style.FooterText.String, "reopened footer text")
    fields = doc.getTextFields().createEnumeration()
    page_numbers = 0
    while fields.hasMoreElements():
        field = fields.nextElement()
        if field.supportsService("com.sun.star.text.TextField.PageNumber"):
            page_numbers += 1
    require(page_numbers >= 1, "reopened footer lacks real page-number field")
    require("MingUndoToken" not in doc.Text.String and "青岚" in doc.Text.String
            and doc.TextTables.getCount() == 1 and doc.GraphicObjects.getCount() == 1,
            "existing Writer content or undo result lost")
    return {"heading_styles": styles, "automatic_indices": 1, "page_number_fields": page_numbers,
            "original_table": 1, "original_image": 1, "undo_result_preserved": True}


RECORDS = (("Record", "Units", "Status"), ("Alpha", 4.0, "Ready"),
           ("Delta", 1.0, "Hold"), ("Beta", 8.0, "Ready"), ("Gamma", 3.0, "Hold"))
SORTED = (("Beta", 8, "Ready"), ("Alpha", 4, "Ready"), ("Gamma", 3, "Hold"), ("Delta", 1, "Hold"))


def rows(data):
    return tuple((row[0], int(row[1]), row[2]) for row in data.getCellRangeByName("A2:C5").getDataArray())


def row_visibility(data):
    return [bool(data.getRows().getByIndex(i).IsVisible) for i in range(1, 5)]


def calc_edit(doc, case):
    sheets = doc.getSheets()
    sheets.insertNewByName("QAData", sheets.getCount())
    data = sheets.getByName("QAData")
    data.getCellRangeByName("A1:C5").setDataArray(RECORDS)
    records = data.getCellRangeByName("A2:C5")
    key = uno.createUnoStruct("com.sun.star.table.TableSortField")
    key.Field = 1
    key.IsAscending = False
    key.FieldType = uno.Enum("com.sun.star.table.TableSortFieldType", "NUMERIC")
    fields = uno.Any("[]com.sun.star.table.TableSortField", (key,))
    records.sort((qa.prop("SortFields", fields), qa.prop("ContainsHeader", False), qa.prop("IsSortColumns", False)))
    require(rows(data) == SORTED, "sort did not move complete rows by descending numeric units")
    step(case, "numeric_sort", [list(row) for row in rows(data)])

    filter_range = data.getCellRangeByName("A1:C5")
    databases = doc.DatabaseRanges
    databases.addNewByName("MingQAFilter", filter_range.getRangeAddress())
    database = databases.getByName("MingQAFilter")
    database.AutoFilter = True
    descriptor = database.getFilterDescriptor()
    descriptor.ContainsHeader = True
    descriptor.UseRegularExpressions = False
    criterion = uno.createUnoStruct("com.sun.star.sheet.TableFilterField")
    criterion.Field = 2
    criterion.IsNumeric = False
    criterion.StringValue = "Ready"
    criterion.Operator = uno.Enum("com.sun.star.sheet.FilterOperator", "EQUAL")
    descriptor.setFilterFields((criterion,))
    filter_range.filter(descriptor)
    require(row_visibility(data) == [True, True, False, False], "real filter did not hide Hold records")
    step(case, "filter_applied", {"criterion": "Status = Ready", "data_row_visibility": row_visibility(data)})

    formulas = sheets.getByIndex(1)
    formulas.getCellRangeByName("B3").Formula = "=SUM(QAData.B2:B5)"
    formulas.getCellRangeByName("B4").Formula = "=SUBTOTAL(109;QAData.B2:B5)"
    doc.calculateAll()
    require(formulas.getCellRangeByName("B3").Value == 16 and formulas.getCellRangeByName("B4").Value == 12,
            "cross-sheet SUM or filter-sensitive SUBTOTAL incorrect")
    step(case, "cross_sheet_values", {"SUM": 16, "SUBTOTAL_VISIBLE": 12})

    data.getCellRangeByName("E7:F9").setDataArray((("Category", "Units"), ("QAChartA", 4.0), ("QAChartB", 8.0)))
    rect = uno.createUnoStruct("com.sun.star.awt.Rectangle")
    rect.X, rect.Y, rect.Width, rect.Height = 100, 3800, 13000, 7500
    address = data.getCellRangeByName("E7:F9").getRangeAddress()
    data.getCharts().addNewByName("MingQAChart", rect, (address,), True, True)
    require(data.getCharts().getCount() == 1, "new Calc chart not created")
    doc.CurrentController.setActiveSheet(data)


def calc_verify(doc):
    sheets = doc.getSheets()
    require(sheets.getCount() == 3, "reopened sheet count")
    data = sheets.getByName("QAData")
    require(rows(data) == SORTED, "reopened sorted row values/order")
    require(row_visibility(data) == [True, True, False, False], "reopened filter row visibility")
    ranges = doc.DatabaseRanges
    matching = []
    for name in ranges.getElementNames():
        candidate = ranges.getByName(name)
        area = candidate.getDataArea()
        if (area.Sheet, area.StartColumn, area.StartRow, area.EndColumn, area.EndRow) == (2, 0, 0, 2, 4):
            matching.append(candidate)
    require(any(item.AutoFilter for item in matching), "reopened filter range and controls absent")
    conditions = [field for item in matching for field in item.getFilterDescriptor().getFilterFields()]
    require(any(field.Field == 2 and field.StringValue == "Ready" and str(field.Operator.value) == "EQUAL"
                for field in conditions), "reopened filter criterion absent")
    doc.calculateAll()
    formulas = sheets.getByIndex(1)
    for cell_name, keyword, value in (("B3", "SUM", 16), ("B4", "SUBTOTAL", 12)):
        cell = formulas.getCellRangeByName(cell_name)
        require(keyword in cell.Formula.upper() and "QADATA" in cell.Formula.upper() and cell.Value == value,
                "reopened cross-sheet " + keyword)
    first = sheets.getByIndex(0)
    require(first.getCharts().getCount() == 1 and first.getCellRangeByName("B5").Value == 18,
            "original formula/chart lost")
    charts = data.getCharts()
    require(charts.getCount() == 1, "new chart missing after reopen")
    chart = charts.getByIndex(0).getEmbeddedObject()
    # Read the chart model's numeric series. Sheet data alone cannot prove a chart was preserved.
    series = chart.getData().getData()
    numeric = [float(cell) for series_row in series for cell in series_row]
    require(numeric == [4.0, 8.0], "reopened chart numeric series")
    return {"sheets": 3, "sorted_units": [row[1] for row in rows(data)],
            "filter_row_visibility": row_visibility(data), "filter_criterion": "Status = Ready",
            "cross_sheet_SUM": 16, "cross_sheet_SUBTOTAL": 12, "new_chart_series": numeric,
            "original_chart": 1, "original_formula_value": 18}


def add_shape(doc, page, kind, x, y, width, height):
    shape = doc.createInstance("com.sun.star.drawing." + kind)
    page.add(shape)
    point = uno.createUnoStruct("com.sun.star.awt.Point")
    point.X, point.Y = x, y
    size = uno.createUnoStruct("com.sun.star.awt.Size")
    size.Width, size.Height = width, height
    shape.setPosition(point)
    shape.setSize(size)
    return shape


def page_shapes(page):
    return [page.getByIndex(i) for i in range(page.getCount())]


def slide_text(page):
    return [getattr(shape, "String", "") for shape in page_shapes(page)]


def impress_edit(doc, remote, case):
    pages = doc.getDrawPages()
    require(pages.getCount() == 2, "source fixture slide count")
    source_titles = [slide_text(pages.getByIndex(i)) for i in range(2)]
    step(case, "source_slide_titles", source_titles)
    require(any("青岚流光" in text and "进度汇报" in text for text in source_titles[0])
            and any("本周计划" in text for text in source_titles[1]), "source fixture slide text")
    # Impress inserts AFTER its zero-based argument. Index 0 inserts between
    # the two existing fixture slides, preserving their relative order.
    inserted = pages.insertNewByIndex(0)
    require(pages.getCount() == 3 and slide_text(pages.getByIndex(0)) == source_titles[0]
            and slide_text(pages.getByIndex(2)) == source_titles[1], "slide order immediately after insertion")
    # Remove automatic layout placeholders only from the newly inserted synthetic slide.
    for shape in page_shapes(inserted):
        inserted.remove(shape)
    text = add_shape(doc, inserted, "TextShape", 1800, 1300, 20000, 1500)
    text.String = "MingSlideInserted"
    text.CharHeight = 28.0
    rect = add_shape(doc, inserted, "RectangleShape", 16200, 4200, 5500, 5400)
    # Set the actual solid fill (rather than relying on the template's prior
    # fill style or opacity) alongside the explicit RGB value.
    rect.FillStyle = uno.Enum("com.sun.star.drawing.FillStyle", "SOLID")
    rect.FillColor = 0x2B9587
    rect.FillTransparence = 0
    rect.String = "MingShape"
    step(case, "rectangle_direct_property", shape_details(rect))
    require(rectangle_type(rect) and rect.FillColor == 0x2B9587
            and rect.FillStyle.value == "SOLID" and rect.FillTransparence == 0,
            "original editable rectangle did not acquire the requested solid RGB fill")
    provider = remote.ServiceManager.createInstanceWithContext("com.sun.star.graphic.GraphicProvider", remote)
    graphic = provider.queryGraphic((qa.prop("URL", (ROOT / "mountains.png").as_uri()),))
    require(graphic is not None, "local generated image failed to load")
    image = add_shape(doc, inserted, "GraphicObjectShape", 1800, 4100, 12600, 4200)
    image.Graphic = graphic

    title = next((shape for shape in page_shapes(pages.getByIndex(2))
                  if "本周计划" in getattr(shape, "String", "")), None)
    require(title is not None, "original slide after insertion could not be found")
    title.String = "本周计划 MingSlideReview"
    doc.CurrentController.setCurrentPage(inserted)
    if case["format"] == "pptx":
        # Preserve a same-run control of the direct-property-only edit observed
        # in the prior CI. Use the real export filter; never rewrite the package.
        filter_name = next((prop.Value for prop in doc.getArgs() if prop.Name == "FilterName"), None)
        require(filter_name, "current PPTX import/export filter is unknown")
        control = ROOT / "PptxDirectPropertyControl.pptx"
        doc.storeToURL(control.as_uri(), (qa.prop("FilterName", filter_name), qa.prop("Overwrite", False)))
        control_evidence = pptx_rectangle_evidence(control)
        control_evidence["filter_name"] = filter_name
        step(case, "direct_property_pptx_control", control_evidence)
    elif case["format"] == "odp":
        control = ROOT / "OdpDirectPropertyControl.odp"
        doc.storeToURL(control.as_uri(), (qa.prop("FilterName", "impress8"), qa.prop("Overwrite", False)))
        step(case, "direct_property_odp_control", odp_rectangle_evidence(control))

    apply_unthemed_fill(doc, remote, rect, case)
    require("MingSlideInserted" in slide_text(pages.getByIndex(1))
            and "本周计划 MingSlideReview" in slide_text(pages.getByIndex(2)),
            "new middle slide and edited original title")
    step(case, "slide_inserted", {"page_index": 1, "objects": ["text", "rectangle", "generated image"],
                                   "slide_texts_after_edit": [slide_text(pages.getByIndex(i)) for i in range(3)]})


def picture(page):
    return next((shape for shape in page_shapes(page) if "GraphicObjectShape" in shape.ShapeType), None)


def rectangle_type(shape):
    if shape.ShapeType.endswith(".RectangleShape"):
        return "native_rectangle"
    # The PPTX importer may represent an Office preset rectangle as a custom
    # shape. Verify its actual geometry type, not any shape with matching text.
    if shape.ShapeType.endswith(".CustomShape"):
        geometry = {prop.Name: prop.Value for prop in shape.CustomShapeGeometry}
        if geometry.get("Type") in ("ooxml-rect", "rectangle"):
            return str(geometry["Type"])
    return None


def shape_details(shape):
    position, size = shape.getPosition(), shape.getSize()
    props = shape.getPropertySetInfo()
    details = {"shape_type": shape.ShapeType, "text": getattr(shape, "String", ""),
               "position_mm100": [position.X, position.Y], "size_mm100": [size.Width, size.Height]}
    for name in ("FillColor", "FillStyle", "FillTransparence", "CornerRadius",
                 "FillColorTheme", "FillColorLumMod", "FillColorLumOff"):
        if props.hasPropertyByName(name):
            value = shape.getPropertyValue(name)
            details[name] = getattr(value, "value", value)
    if props.hasPropertyByName("FillComplexColor"):
        complex_color = shape.getPropertyValue("FillComplexColor")
        details["FillComplexColor"] = {"type": complex_color.getType(),
                                       "theme_color_type": complex_color.getThemeColorType()} if complex_color else None
    if props.hasPropertyByName("CustomShapeGeometry"):
        geometry = {prop.Name: prop.Value for prop in shape.CustomShapeGeometry}
        details["custom_geometry_type"] = str(geometry.get("Type"))
    details["rectangle_type"] = rectangle_type(shape)
    return details


def apply_unthemed_fill(doc, remote, rect, case):
    # The 25.2 drawing command accepts an RGB argument for the actual selection.
    # Assigning FillColor alone changes the RGB cache but can leave the theme
    # index bound to accent1; the PPTX exporter then serializes a schemeClr.
    controller = doc.CurrentController
    require(controller.select(rect), "Impress rectangle selection for fill command failed")
    dispatcher = remote.ServiceManager.createInstanceWithContext("com.sun.star.frame.DispatchHelper", remote)
    for color in (0xD2A650, 0x2B9587):
        dispatcher.executeDispatch(controller.Frame, ".uno:FillColor", "", 0,
                                   (qa.prop("FillColor.Color", uno.Any("long", color)),))
        require(rect.FillColor == color and rect.FillStyle.value == "SOLID",
                "Impress fill command failed to apply RGB " + hex(color))
    step(case, "rectangle_after_fill_dispatch", shape_details(rect))

    # The shape property map has a distinct short FillColorTheme, whose value
    # -1 is Unknown in the 25.2 theme enum. Setting it is the supported way
    # to specify no theme binding if the UI command retained a theme index.
    # Also reset luminance transforms if present to express literal RGB.
    if rect.FillColorTheme != -1:
        rect.setPropertyValue("FillColorTheme", uno.Any("short", -1))
        rect.setPropertyValue("FillColorLumMod", uno.Any("short", 10000))
        rect.setPropertyValue("FillColorLumOff", uno.Any("short", 0))
        rect.FillColor = 0x2B9587
        step(case, "rectangle_theme_unbound_explicitly", True)
    details = shape_details(rect)
    step(case, "rectangle_before_store", details)
    require(details.get("FillColorTheme") == -1
            and (details.get("FillComplexColor") or {}).get("theme_color_type") == -1
            and details["FillColor"] == 0x2B9587 and details["FillStyle"] == "SOLID"
            and details["FillTransparence"] == 0,
            "selected rectangle still has a theme binding or an incorrect direct color")


OOXML_NS = {"p": "http://schemas.openxmlformats.org/presentationml/2006/main",
            "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
            "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
            "pkg": "http://schemas.openxmlformats.org/package/2006/relationships"}


def xml_summary(node):
    return ET.tostring(node, encoding="unicode")[:1200] if node is not None else None


def pptx_rectangle_evidence(path):
    # Read the serialized second slide in presentation order, independently
    # of the live UNO model. Our package contains only synthetic test content.
    with zipfile.ZipFile(path) as archive:
        manifest = ET.fromstring(archive.read("ppt/presentation.xml"))
        entries = manifest.findall("./p:sldIdLst/p:sldId", OOXML_NS)
        require(len(entries) == 3, "OOXML does not list three slides")
        relation = entries[1].get("{" + OOXML_NS["r"] + "}id")
        rels = ET.fromstring(archive.read("ppt/_rels/presentation.xml.rels"))
        targets = [item.get("Target") for item in rels.findall("pkg:Relationship", OOXML_NS)
                   if item.get("Id") == relation and item.get("TargetMode", "Internal") == "Internal"]
        require(len(targets) == 1 and targets[0], "OOXML middle-slide relationship")
        target = targets[0]
        slide_path = target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join("ppt", target))
        require(re.fullmatch(r"ppt/slides/slide[0-9]+\.xml", slide_path) is not None, "OOXML middle-slide path")
        content = archive.read(slide_path)
    slide = ET.fromstring(content)
    matches = [shape for shape in slide.findall("./p:cSld/p:spTree/p:sp", OOXML_NS)
               if "".join(node.text or "" for node in shape.findall(".//a:t", OOXML_NS)) == "MingShape"]
    evidence = {"slide_part": slide_path, "slide_sha256": hashlib.sha256(content).hexdigest(),
                "editable_rectangle_matches": len(matches)}
    if len(matches) != 1:
        return evidence
    shape = matches[0]
    properties = shape.find("p:spPr", OOXML_NS)
    if properties is None:
        return evidence
    transform = properties.find("a:xfrm", OOXML_NS)
    preset = properties.find("a:prstGeom", OOXML_NS)
    custom_geometry = properties.find("a:custGeom", OOXML_NS)
    fill = properties.find("a:solidFill", OOXML_NS)
    rgb = fill.find("a:srgbClr", OOXML_NS) if fill is not None else None
    offset = transform.find("a:off", OOXML_NS) if transform is not None else None
    extent = transform.find("a:ext", OOXML_NS) if transform is not None else None
    evidence.update({
        "shape_xml_sha256": hashlib.sha256(ET.tostring(shape)).hexdigest(),
        "preset_geometry": preset.get("prst") if preset is not None else None,
        "custom_geometry_xml": xml_summary(custom_geometry),
        "fill_xml": xml_summary(fill),
        "shape_style_xml": xml_summary(shape.find("p:style", OOXML_NS)),
        "solid_rgb": rgb.get("val") if rgb is not None else None,
        "rgb_transforms": [{node.tag.rsplit("}", 1)[-1]: dict(node.attrib)} for node in rgb] if rgb is not None else None,
        "transform_xml": xml_summary(transform),
        "position_emu": [int(offset.get("x")), int(offset.get("y"))] if offset is not None else None,
        "size_emu": [int(extent.get("cx")), int(extent.get("cy"))] if extent is not None else None,
    })
    return evidence


ODF_NS = {"office": "urn:oasis:names:tc:opendocument:xmlns:office:1.0",
          "draw": "urn:oasis:names:tc:opendocument:xmlns:drawing:1.0",
          "style": "urn:oasis:names:tc:opendocument:xmlns:style:1.0",
          "text": "urn:oasis:names:tc:opendocument:xmlns:text:1.0",
          "svg": "urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0",
          "presentation": "urn:oasis:names:tc:opendocument:xmlns:presentation:1.0",
          "xlink": "http://www.w3.org/1999/xlink"}


def odf_name(prefix, name):
    return "{" + ODF_NS[prefix] + "}" + name


def odf_text(element):
    return ["".join(node.itertext()).strip() for node in element.findall(".//text:p", ODF_NS)]


def odf_length(value):
    if value is None:
        return None
    match = re.fullmatch(r"(-?[0-9]+(?:\.[0-9]+)?)(cm|mm|in|pt)", value)
    require(match is not None, "unsupported ODF shape length: " + value)
    scale = {"cm": Decimal(1000), "mm": Decimal(100), "in": Decimal(2540),
             "pt": Decimal(2540) / Decimal(72)}
    return float(Decimal(match.group(1)) * scale[match.group(2)])


def odf_style_chain(rectangle, content, styles):
    # Automatic styles in content.xml are local to the slide document; named
    # parents and default styles are ordinarily in styles.xml.
    indexed, defaults = {}, {}
    for source, root in (("content.xml", content), ("styles.xml", styles)):
        for node in root.findall(".//style:style", ODF_NS):
            family = node.get(odf_name("style", "family"))
            name = node.get(odf_name("style", "name"))
            indexed.setdefault((family, name), (source, node))
        for node in root.findall(".//style:default-style", ODF_NS):
            defaults.setdefault(node.get(odf_name("style", "family")), (source, node))
    name = rectangle.get(odf_name("draw", "style-name"))
    family = "graphic"
    if not name:
        name = rectangle.get(odf_name("presentation", "style-name"))
        family = "presentation"
    require(name and (family, name) in indexed, "ODF rectangle style missing")
    chain, seen = [], set()
    while name:
        key = (family, name)
        require(key not in seen and key in indexed, "ODF graphic style parent missing or cyclic")
        seen.add(key)
        source, node = indexed[key]
        chain.append((source, name, node))
        name = node.get(odf_name("style", "parent-style-name"))
    if family in defaults:
        source, node = defaults[family]
        chain.append((source, "<default:" + family + ">", node))
    return chain


def odp_rectangle_evidence(path):
    with zipfile.ZipFile(path) as archive:
        content_bytes = archive.read("content.xml")
        styles_bytes = archive.read("styles.xml")
        entries = set(archive.namelist())
    content, styles = ET.fromstring(content_bytes), ET.fromstring(styles_bytes)
    pages = content.findall("./office:body/office:presentation/draw:page", ODF_NS)
    evidence = {"content_sha256": hashlib.sha256(content_bytes).hexdigest(),
                "styles_sha256": hashlib.sha256(styles_bytes).hexdigest(),
                "pages": len(pages), "page_text": [odf_text(page) for page in pages]}
    if len(pages) != 3:
        return evidence
    evidence["embedded_images_by_page"] = [
        sum(1 for image in page.findall(".//draw:image", ODF_NS)
            if posixpath.normpath(image.get(odf_name("xlink", "href")) or "") in entries)
        for page in pages
    ]
    rectangles = [shape for shape in pages[1].findall("draw:rect", ODF_NS) if odf_text(shape) == ["MingShape"]]
    evidence["editable_rectangle_matches"] = len(rectangles)
    if len(rectangles) != 1:
        return evidence
    rect = rectangles[0]
    chain = odf_style_chain(rect, content, styles)
    graphics = []
    for source, name, node in chain:
        properties = node.find("style:graphic-properties", ODF_NS)
        if properties is None:
            continue
        complex_nodes = [item for item in properties if item.tag.rsplit("}", 1)[-1] == "fill-complex-color"]
        theme_types = [value for item in complex_nodes for attr, value in item.attrib.items()
                       if attr.rsplit("}", 1)[-1] == "theme-type"]
        graphics.append({"source": source, "style_name": name,
                         "fill": properties.get(odf_name("draw", "fill")),
                         "fill_color": properties.get(odf_name("draw", "fill-color")),
                         "opacity": properties.get(odf_name("draw", "opacity")),
                         "fill_complex_color_xml": [xml_summary(item) for item in complex_nodes],
                         "theme_types": theme_types})
    effective = {key: next((item[key] for item in graphics if item[key] is not None), None)
                 for key in ("fill", "fill_color", "opacity")}
    bindings = [{"source": item["source"], "style_name": item["style_name"], "theme_types": item["theme_types"],
                 "direct_shape_style": item["style_name"] == chain[0][1]}
                for item in graphics if any(str(theme).lower() not in ("unknown", "none", "-1")
                                            for theme in item["theme_types"])]
    evidence.update({
        "rectangle_xml_sha256": hashlib.sha256(ET.tostring(rect)).hexdigest(),
        "rectangle_element": rect.tag, "rectangle_style_name": chain[0][1],
        "position_mm100": [odf_length(rect.get(odf_name("svg", name))) for name in ("x", "y")],
        "size_mm100": [odf_length(rect.get(odf_name("svg", name))) for name in ("width", "height")],
        "transform": rect.get(odf_name("draw", "transform")),
        "corner_radius": rect.get(odf_name("draw", "corner-radius")),
        "effective_graphic_properties": effective, "graphic_style_chain": graphics,
        "serialized_theme_bindings": bindings,
    })
    return evidence


def require_odf_rectangle(serialized, position, size):
    text = serialized["page_text"]
    require(serialized["pages"] == 3 and any("青岚流光" in item and "进度汇报" in item for item in text[0])
            and "MingSlideInserted" in text[1] and "MingShape" in text[1]
            and any("本周计划" in item and "MingSlideReview" in item for item in text[2]),
            "serialized ODF page sequence or text differs")
    require(all(count >= 1 for count in serialized["embedded_images_by_page"]),
            "serialized ODF lost an embedded slide image")
    require(serialized["editable_rectangle_matches"] == 1, "serialized ODF editable draw:rect missing")
    effective = serialized["effective_graphic_properties"]
    require(effective["fill"] == "solid" and str(effective["fill_color"] or "").lower() == "#2b9587"
            and (effective["opacity"] is None or Decimal(effective["opacity"].rstrip("%")) == 100),
            "serialized ODF rectangle draw:fill-color, style or opacity differs")
    require(serialized["transform"] is None and (serialized["corner_radius"] is None or odf_length(serialized["corner_radius"]) == 0)
            and all(actual is not None and abs(actual - expected) <= 1
                    for actual, expected in zip(serialized["position_mm100"], position))
            and all(actual is not None and abs(actual - expected) <= 1
                    for actual, expected in zip(serialized["size_mm100"], size)),
            "serialized ODF rectangle placement, size or corner geometry differs")


def impress_evidence(doc, path):
    pages = doc.getDrawPages()
    evidence = {"middle_slide_shapes": [shape_details(shape) for shape in page_shapes(pages.getByIndex(1))]
                if pages.getCount() >= 2 else []}
    if path.suffix.lower() == ".pptx":
        evidence["pptx"] = pptx_rectangle_evidence(path)
    elif path.suffix.lower() == ".odp":
        evidence["odp"] = odp_rectangle_evidence(path)
    return evidence


def require_rectangle_evidence(evidence):
    expected_position, expected_size = [16200, 4200], [5500, 5400]
    shapes = [shape for shape in evidence["middle_slide_shapes"] if shape["text"] == "MingShape"]
    require(len(shapes) == 1, "reopened rectangle text is not a single editable shape")
    rect = shapes[0]
    require(rect["rectangle_type"], "reopened UNO rectangle geometry/type: " + str(rect["shape_type"])
            + " / " + str(rect.get("custom_geometry_type")))
    require(rect.get("FillStyle") == "SOLID" and rect.get("FillColor") == 0x2B9587
            and rect.get("FillTransparence") == 0, "reopened UNO rectangle fill: "
            + str([rect.get(key) for key in ("FillStyle", "FillColor", "FillTransparence")]))
    if "pptx" in evidence:
        require(rect.get("FillColorTheme") == -1
                and (rect.get("FillComplexColor") or {}).get("theme_color_type") == -1,
                "reopened UNO rectangle regained a theme binding")
    require(all(abs(actual - expected) <= 120 for actual, expected in zip(rect["position_mm100"], expected_position))
            and all(abs(actual - expected) <= 120 for actual, expected in zip(rect["size_mm100"], expected_size)),
            "reopened UNO rectangle placement/size")
    if "pptx" in evidence:
        serialized = evidence["pptx"]
        require(serialized["editable_rectangle_matches"] == 1 and serialized.get("preset_geometry") == "rect",
                "serialized OOXML editable preset rectangle missing")
        require(str(serialized.get("solid_rgb") or "").upper() == "2B9587" and
                all(item == {"alpha": {"val": "100000"}} for item in serialized.get("rgb_transforms") or []),
                "serialized OOXML rectangle fill differs")
        position, size = serialized.get("position_emu"), serialized.get("size_emu")
        require(position is not None and size is not None
                and all(abs(actual - expected * 360) <= 120 * 360 for actual, expected in zip(position, expected_position))
                and all(abs(actual - expected * 360) <= 120 * 360 for actual, expected in zip(size, expected_size)),
                "serialized OOXML rectangle transform")
    elif "odp" in evidence:
        require_odf_rectangle(evidence["odp"], expected_position, expected_size)
    return rect


def impress_verify(doc, evidence):
    pages = doc.getDrawPages()
    require(pages.getCount() == 3, "reopened slide count")
    first, inserted, last = (pages.getByIndex(i) for i in range(3))
    require(any("青岚流光" in text and "进度汇报" in text for text in slide_text(first))
            and picture(first) is not None, "original first slide lost")
    require("MingSlideInserted" in slide_text(inserted), "reopened inserted slide text")
    require(any("本周计划" in text and "MingSlideReview" in text for text in slide_text(last))
            and picture(last) is not None, "last slide edit/original image lost")
    rectangle = require_rectangle_evidence(evidence)
    image = picture(inserted)
    require(image is not None and image.Graphic is not None, "reopened inserted embedded image")
    size, point = image.getSize(), image.getPosition()
    require(abs(size.Width - 12600) <= 120 and abs(size.Height - 4200) <= 120
            and abs(point.X - 1800) <= 120 and abs(point.Y - 4100) <= 120,
            "reopened picture geometry")
    result = {"slides": 3, "original_slide_order_preserved": True, "inserted_slide_index": 1,
            "new_picture_size_mm100": [size.Width, size.Height],
            "new_picture_position_mm100": [point.X, point.Y], "colored_rectangle": True,
            "rectangle_type": rectangle["rectangle_type"], "rectangle_geometry_mm100": {
                "position": rectangle["position_mm100"], "size": rectangle["size_mm100"]},
            "editable_text": True}
    if "odp" in evidence:
        serialized = evidence["odp"]
        bindings = serialized["serialized_theme_bindings"]
        theme = rectangle.get("FillColorTheme")
        complex_theme = (rectangle.get("FillComplexColor") or {}).get("theme_color_type")
        rebound = theme != -1 or complex_theme != -1
        result["odf_color_fidelity"] = {"serialized_rgb": serialized["effective_graphic_properties"]["fill_color"],
                                        "reopened_rgb": "#%06x" % rectangle["FillColor"], "matched": True}
        result["odf_theme_metadata"] = {
            "before_store_theme_index": -1, "reopened_theme_index": theme,
            "reopened_complex_theme_index": complex_theme, "preserved": not rebound,
            "serialized_style_chain_theme_bindings": bindings,
            "serialized_binding_location": (
                "direct_shape_style" if any(item["direct_shape_style"] for item in bindings)
                else "ancestor_or_default_style" if bindings else "no_binding_found_in_shape_style_chain"
            ),
            "warning": "Theme mutation and later ODP-to-PPTX color fidelity are unverified; "
                       "reopened theme metadata changed despite preserved literal RGB." if rebound
                       else "Theme mutation and later ODP-to-PPTX color fidelity are unverified.",
        }
    return result


def pdf_verify(path, family):
    result = subprocess.run(["pdftotext", "-layout", str(path), "-"], check=True,
                            universal_newlines=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20)
    count = files.inspect(path)["pages"]
    pages = result.stdout.rstrip("\f\n").split("\f")
    require(len(pages) == count, "PDF page count differs from extracted text")
    whole = "\n".join(pages)
    if family == "writer":
        require(count >= 2 and all(token in whole for token in
                                   ("MingQAHeader", "Ming body one", "Ming body two", "MingAtlasFinal",
                                    "MingAtlasDetail", "Ming QA Contents")), "Writer PDF body/TOC/header")
        require(whole.count("MingAtlasFinal") >= 2 and whole.count("MingAtlasDetail") >= 2,
                "Writer PDF does not contain both headings and generated index entries")
        require(all(re.search(rf"\bMing\s+Page\s+{i}\b", page) for i, page in enumerate(pages, 1)),
                "Writer PDF does not render sequential footer page numbers")
    elif family == "calc":
        require(all(token in whole for token in ("Beta", "Alpha", "QAChartA", "QAChartB")),
                "Calc PDF lacks visible records/chart source")
        require("Gamma" not in whole and "Delta" not in whole, "Calc PDF exposes filtered-out records")
    else:
        require(count == 3 and "MingSlideInserted" in pages[1] and "MingShape" in pages[1]
                and "MingSlideReview" in pages[2], "Impress PDF changed slide order or content")
    return {"pages": count, "content_assertions_passed": True, "sha256": qa.sha(path)}


CONFIG = (
    ("writer", "Paper27", "docx", "odt", "writer8", "writer_pdf_Export"),
    ("calc", "Sheet27", "xlsx", "ods", "calc8", "calc_pdf_Export"),
    ("impress", "Slides27", "pptx", "odp", "impress8", "impress_pdf_Export"),
)


def edit_and_verify(desktop, remote, library, family, source, kind, pdf_filter, case):
    digest = qa.sha(source)
    copy = files.acquire(library, source, title="Extended-" + kind)
    require(qa.sha(copy.original) == qa.sha(copy.file) == digest, "protected duplicate is not byte-exact")
    require(copy.original.stat().st_ino != copy.file.stat().st_ino and copy.original.stat().st_mode & 0o777 == 0o400,
            "backup is not an independent read-only inode")
    step(case, "acquired", {"source_and_backup_sha256": digest})
    doc = None
    try:
        doc = qa.load(desktop, copy.file)
        doc.CurrentController.Frame.ContainerWindow.setVisible(True)
        if family == "writer":
            writer_edit(doc, case)
            verify = writer_verify
        elif family == "calc":
            calc_edit(doc, case)
            verify = calc_verify
        else:
            impress_edit(doc, remote, case)

            def verify(doc, path, phase):
                evidence = impress_evidence(doc, path)
                step(case, phase + "_shape_evidence", evidence)
                return impress_verify(doc, evidence)
        qa.shot("Extended-" + kind, kind + "-edited")
        doc.store()
        doc.close(True)
        doc = None
        require(qa.sha(copy.file) != digest, "editing did not change the working file")
        doc = qa.load(desktop, copy.file)
        result = verify(doc, copy.file, "working_copy") if family == "impress" else verify(doc)
        step(case, "working_copy_reopened", result)
        doc.close(True)
        doc = None

        saved = files.save_as(copy.file, OUT / ("extended." + kind))
        require(qa.sha(saved) == qa.sha(copy.file), "same-format save-as differs from saved working file")
        doc = qa.load(desktop, saved)
        result = verify(doc, saved, "save_as") if family == "impress" else verify(doc)
        step(case, "save_as_reopened", result)
        if family == "calc":
            doc.CurrentController.setActiveSheet(doc.getSheets().getByName("QAData"))
        elif family == "impress":
            doc.CurrentController.setCurrentPage(doc.getDrawPages().getByIndex(1))
        doc.CurrentController.Frame.ContainerWindow.setVisible(True)
        qa.shot("extended", kind + "-reopened")
        export = OUT / ("extended-" + kind + ".pdf")
        doc.storeToURL(export.as_uri(), (qa.prop("FilterName", pdf_filter), qa.prop("Overwrite", False)))
        step(case, "pdf", pdf_verify(export, family))
        require(qa.sha(source) == qa.sha(copy.original) == digest, "source/backup modified")
        step(case, "protection", {"source_preserved": True, "backup_preserved": True,
                                  "saved_sha256": qa.sha(saved)})
    finally:
        try:
            if doc is not None:
                # Only our disposable working duplicate: discard unfinished edits
                # so a failed assertion cannot leave a modal save prompt.
                doc.setModified(False)
                doc.close(True)
        finally:
            case["source_and_backup_unchanged_at_exit"] = qa.sha(source) == qa.sha(copy.original) == digest
            qa.checkpoint()


def native_source(desktop, library, source, kind, conversion):
    # Convert an unedited working duplicate to a pristine native test source.
    digest = qa.sha(source)
    copy = files.acquire(library, source)
    doc = qa.load(desktop, copy.file, hidden=True)
    native = ROOT / ("Baseline-" + kind + "." + kind)
    try:
        doc.storeToURL(native.as_uri(), (qa.prop("FilterName", conversion), qa.prop("Overwrite", False)))
    finally:
        doc.close(True)
    require(qa.sha(source) == qa.sha(copy.original) == qa.sha(copy.file) == digest, "baseline conversion modified source")
    return native


def start_office(engine, library, kind):
    anchor_title = "Anchor-" + kind
    seed = files.acquire(library, ROOT / "Paper27.docx", title=anchor_title)
    pipe = "papyrusextended" + uuid.uuid4().hex
    profile_arg = "-env:UserInstallation=" + files.profile(library).as_uri()

    def controlled(command):
        require(command[1] == profile_arg and command[-1] == str(seed.file), "unexpected production launch command")
        return engine.start(command[:-1] + ["--norestore", "--accept=pipe,name=" + pipe +
                                             ";urp;StarOffice.ComponentContext", command[-1]])

    files.launch(library, seed.file, start=controlled)
    ctx = uno.getComponentContext()
    resolver = ctx.ServiceManager.createInstanceWithContext("com.sun.star.bridge.UnoUrlResolver", ctx)

    def connect():
        try:
            return resolver.resolve("uno:pipe,name=" + pipe + ";urp;StarOffice.ComponentContext")
        except Exception:
            return None

    remote = qa.wait_for(connect, 50)
    desktop = remote.ServiceManager.createInstanceWithContext("com.sun.star.frame.Desktop", remote)

    def initial():
        loaded = desktop.getCurrentComponent()
        return loaded if loaded and getattr(loaded, "URL", "") else None

    first = qa.wait_for(initial)
    require(Path(uno.fileUrlToSystemPath(first.URL)) == seed.file, "initial GUI document mismatch")
    qa.wait_for(lambda: qa.window(anchor_title))
    engine.ready()
    # Keep the initial, visible working duplicate open for this whole case.
    # Closing it immediately after creating a hidden blank crashed the real
    # LibreOffice process in CI before the actual format test began. A visible
    # anchor makes closing/reopening the tested files independent of the
    # engine's last-visible-document lifecycle.
    return remote, desktop, first, seed


def run_cases():
    office(ROOT)
    for family, stem, original, native, conversion, pdf_filter in CONFIG:
        baseline = ROOT / (stem + "." + original)
        for kind in (original, native):
            print("Extended office case", family, kind, flush=True)
            case = REPORT["cases"][kind] = {"family": family, "format": kind, "passed": False, "checks": {}}
            start = time.monotonic()
            qa.checkpoint()
            # The first CI run exposed a disposed URP bridge after a failed
            # Impress case. Give each format its own engine and product profile
            # so a crashing process cannot contaminate subsequent verification.
            engine = qa.Engine("extended_" + kind)
            try:
                library = qa.Library(ROOT / ("library-" + kind))
                remote, desktop, anchor, seed = start_office(engine, library, kind)
                step(case, "session_anchor", {"visible": True, "format_specific_profile": True})
                source = baseline if kind == original else native_source(desktop, library, baseline, kind, conversion)
                edit_and_verify(desktop, remote, library, family, source, kind, pdf_filter, case)
                require(Path(uno.fileUrlToSystemPath(anchor.URL)) == seed.file and not anchor.isModified()
                        and qa.sha(seed.file) == qa.sha(seed.original) == seed.checksum,
                        "independent session anchor was closed or changed during the case")
                step(case, "session_anchor_preserved", True)
                case["passed"] = True
            except Exception as error:
                # Only synthetic data exist in this session. Keep error categories and local diagnostics.
                case["error"] = {"type": type(error).__name__, "message": str(error)[:500]}
                traceback.print_exc()
            finally:
                # Do not close the anchor through UNO: no work has been written
                # to it, and the isolated engine is stopped after each format.
                engine.close()
                case["elapsed_ms"] = round((time.monotonic() - start) * 1000)
                qa.checkpoint()


def main():
    require(Path("/.dockerenv").exists(), "extended tests require disposable Docker container")
    require({entry.name for entry in Path("/sys/class/net").iterdir()} == {"lo"},
            "extended tests require isolated loopback-only network namespace")
    qa.checkpoint()
    wm = subprocess.Popen(["openbox"], **qa.QUIET)
    try:
        time.sleep(.7)
        run_cases()
    except Exception as error:
        REPORT["fatal"] = {"type": type(error).__name__, "message": str(error)[:500]}
        traceback.print_exc()
    finally:
        wm.terminate()
        wm.wait(timeout=4)
        peak = Path("/sys/fs/cgroup/memory.peak")
        if peak.is_file():
            REPORT["container_peak_bytes"] = peak.read_text().strip()
        expected = {item for _, _, original, native, _, _ in CONFIG for item in (original, native)}
        REPORT["failed"] = sorted(kind for kind in expected if not REPORT["cases"].get(kind, {}).get("passed"))
        REPORT["passed"] = not REPORT["failed"] and "fatal" not in REPORT
        qa.checkpoint()
    return 0 if REPORT["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
