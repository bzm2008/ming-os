"""Real round-trips and safety contracts for the independent New File actions."""
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def generated(tmp_path, monkeypatch):
    for name in ("docx", "pptx", "xlsxwriter", "openpyxl"):
        pytest.importorskip(name)
    build = load(ROOT / "tools/iso27-apps/office-templates.py")
    office = load(ROOT / "assets/ming-office-templates.py")
    directory = tmp_path / "templates"
    build.generate(directory)
    monkeypatch.setattr(office, "TEMPLATE_DIRECTORY", directory)
    monkeypatch.setattr(office, "TEMPLATE_UID", directory.stat().st_uid)
    return office, directory


def test_make_real_blank_office_files_without_launching_any_editor(generated, tmp_path):
    from docx import Document
    from openpyxl import load_workbook
    from pptx import Presentation

    office, _ = generated
    assert [kind for kind, _ in office.available()] == ["docx", "xlsx", "pptx"]
    doc = office.create_blank(tmp_path, "docx")
    sheet = office.create_blank(tmp_path, "xlsx")
    slide = office.create_blank(tmp_path, "pptx")
    assert not any(p.text for p in Document(doc).paragraphs)
    book = load_workbook(sheet)
    assert len(book.sheetnames) == 1 and book.active["A1"].value is None
    assert len(Presentation(slide).slides) == 1
    # Existing files and even dangling symlinks are never overwritten.
    content = doc.read_bytes()
    collision = doc.with_name(doc.stem + " (2)" + doc.suffix)
    collision.symlink_to(tmp_path / "absent")
    second = office.create_blank(tmp_path, "docx")
    assert second.name == doc.stem + " (3).docx"
    assert not any(p.text for p in Document(second).paragraphs)
    assert doc.read_bytes() == content and collision.is_symlink()
    assert not list(tmp_path.glob(".ming-office-*"))


def test_unsafe_template_is_not_suggested_or_published(generated, tmp_path):
    office, templates = generated
    bad = templates / "blank.docx"
    bad.unlink()
    bad.symlink_to(templates / "blank.xlsx")
    (templates / "blank.xlsx").chmod(0o666)
    assert [kind for kind, _ in office.available()] == ["pptx"]
    with pytest.raises((ValueError, OSError)):
        office.create_blank(tmp_path, "docx")
    with pytest.raises(ValueError):
        office.create_blank(tmp_path, "../pptx")
    assert not list(tmp_path.glob("*.docx"))


def test_context_menus_use_one_available_template_list():
    files = (ROOT / "assets/ming-files.py").read_text(encoding="utf-8")
    desktop = (ROOT / "assets/ming-phone-desktop.py").read_text(encoding="utf-8")
    assert "for kind, label in OFFICE.available()" in files
    assert "for kind, label in office.available()" in desktop
    assert "office.create_blank" in desktop and "OFFICE.create_blank" in files
    assert "if STORAGE.local_path(self._write_uri())" in files
    build = (ROOT / "tools/iso27-apps/install").read_text()
    assert 'office-templates.py' in build and '/usr/share/ming-os/office-templates' in build


def test_partial_or_mislabeled_template_is_never_offered(generated):
    office, templates = generated
    (templates / "blank.docx").write_bytes((templates / "blank.xlsx").read_bytes())
    (templates / "blank.pptx").write_bytes(b"PK\x03\x04not a presentation")
    assert [kind for kind, _ in office.available()] == ["xlsx"]


def test_native_desktop_routes_blank_area_menu_to_real_file(generated, tmp_path):
    import ast
    from functools import partial
    from types import SimpleNamespace

    office, _ = generated
    desktop = ROOT / "desktop/shell/ming_shell/desktop_grid_gtk.py"
    parsed = ast.parse(desktop.read_text(encoding="utf-8"))
    grid = next(node for node in parsed.body if getattr(node, "name", None) == "DesktopGrid")
    methods = [node for node in grid.body if getattr(node, "name", None) in ("context", "_new_office_file")]
    menu, notices = [], []
    scope = {"partial": partial, "popup": lambda _anchor, actions, _point: menu.extend(actions),
             "_office_templates": lambda: office, "_desktop_directory": lambda: tmp_path}
    exec(compile(ast.Module(body=methods, type_ignores=[]), str(desktop), "exec"), scope)
    eye = SimpleNamespace(folder=None, layout=SimpleNamespace(containing=lambda _: None, history=[],
                     sort=lambda *_: None), _selection=lambda: [], change=lambda *_: None,
                     _show_desktop_folder=lambda: None, select_all=lambda: None, stage=object(),
                     title=lambda _: "", notice=notices.append, members={}, icons={}, canvas=object())
    eye._new_office_file = partial(scope["_new_office_file"], eye)
    scope["context"](eye, None, (30, 30))
    assert not list(tmp_path.glob("*.docx"))
    dict(menu)["新建 Word 文档"]()
    from docx import Document

    assert not any(p.text for p in Document(tmp_path / "新建文档.docx").paragraphs)
    assert "桌面文件夹" in notices[-1]
    assert "打开桌面文件夹" in dict(menu)
