"""Real round-trips and safety contracts for the independent New File actions."""
import errno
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


@pytest.mark.parametrize("hardlink_errno", sorted({errno.EOPNOTSUPP, errno.ENOTSUP}))
def test_create_on_filesystem_without_hardlinks(generated, tmp_path, monkeypatch, hardlink_errno):
    import os

    from docx import Document

    office, _ = generated
    target = tmp_path / "外部磁盘·项目"
    target.mkdir()
    occupied = target / "新建文档.docx"
    occupied.write_bytes(b"preserve")

    def missing_links(*_args, **_kwargs):
        raise OSError(hardlink_errno, "this filesystem has no hard links")

    monkeypatch.setattr(os, "link", missing_links)
    output = office.create_blank(target, "docx")
    assert output.name == "新建文档 (2).docx"
    assert Document(output).paragraphs == []
    assert occupied.read_bytes() == b"preserve"
    assert output.stat().st_mode & 0o777 == 0o600
    assert not list(target.glob(".ming-office-*"))


def test_missing_hardlinks_does_not_leave_partial_output_on_cancel(generated, tmp_path, monkeypatch):
    import os

    office, _ = generated

    def missing_links(*_args, **_kwargs):
        raise OSError(errno.EOPNOTSUPP, "this filesystem has no hard links")

    count = 0

    def cancelled():
        nonlocal count
        count += 1
        if count == 3:
            raise InterruptedError("cancelled")

    monkeypatch.setattr(os, "link", missing_links)
    with pytest.raises(InterruptedError):
        office.create_blank(tmp_path, "xlsx", check=cancelled)
    assert not list(tmp_path.glob("*.xlsx"))
    assert not list(tmp_path.glob(".ming-office-*"))


@pytest.fixture
def files_background_actions(generated, tmp_path):
    import ast
    from functools import partial
    from types import SimpleNamespace

    office, _ = generated
    source = ROOT / "assets/ming-files.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    window = next(node for node in ast.walk(tree)
                  if isinstance(node, ast.ClassDef) and node.name == "MingFiles")
    methods = [node for node in window.body if getattr(node, "name", None)
               in ("_write_uri", "_show_background_menu", "_new_office_file", "_live_location")]
    menu, reloads, notices, tasks = {}, [], [], []

    class Widget:
        def __init__(self, **kwargs):
            self.label = kwargs.get("label")

        def connect(self, why, action):
            if why == "clicked":
                menu[self.label] = partial(action, self)

        def __getattr__(self, _name):
            return lambda *_args, **_kwargs: None

    dest = tmp_path / "资料 与表格"
    dest.mkdir()
    source_uri = dest.as_uri()
    storage = SimpleNamespace(HOME="home", ALL="all", TITLES={"devices"},
                              local_path=lambda uri: dest if uri == source_uri else None)
    scope = {"Gtk": SimpleNamespace(Popover=Widget, Box=Widget, Button=Widget,
                                    Orientation=SimpleNamespace(VERTICAL=0)),
             "Gdk": SimpleNamespace(Rectangle=SimpleNamespace), "STORAGE": storage,
             "MODEL": SimpleNamespace(TRASH_URI="trash"), "OFFICE": office, "Path": Path}
    exec(compile(ast.Module(body=methods, type_ignores=[]), str(source), "exec"), scope)
    window = SimpleNamespace(has_location=True, pending_query=False, clipboard_uri=None,
                             toast=notices.append, reload=lambda: reloads.append(True),
                             model=SimpleNamespace(current_uri=source_uri),
                             # Match MingFiles.__init__; these are security state,
                             # not substitutes for the actual guard methods.
                             _disk_guards={}, _readonly_points=set(), current_popover=None,
                             _new_file_dialog=lambda: None, _new_folder_dialog=lambda: None)

    def run_task(_title, job, done):
        tasks.append(_title)
        done(job(SimpleNamespace(raise_if_cancelled=lambda: None), None))

    window._storage_task = run_task
    window._write_uri = partial(scope["_write_uri"], window)
    window._live_location = partial(scope["_live_location"], window)
    window._new_office_file = partial(scope["_new_office_file"], window)
    return scope, window, dest, menu, notices, reloads, tasks


def test_files_background_actions_create_real_file_in_open_directory(files_background_actions):
    from openpyxl import load_workbook

    scope, window, dest, menu, notices, reloads, tasks = files_background_actions
    scope["_show_background_menu"](window, object(), 21, 12)
    assert not list(dest.glob("*.xlsx"))
    menu["新建 Excel 表格"]()
    filename = dest / "新建表格.xlsx"
    assert load_workbook(filename).active["A1"].value is None
    assert filename.stat().st_mode & 0o777 == 0o600
    assert "新建表格.xlsx" in notices[-1] and reloads == [True]
    assert tasks == ["正在新建办公文件"]

    menu.clear()
    window.model.current_uri = "smb://not-a-local-path/"
    scope["_show_background_menu"](window, object(), 3, 4)
    assert "新建 Excel 表格" not in menu


def test_files_background_actions_refuse_readonly_directory_and_parent(files_background_actions):
    scope, window, dest, menu, notices, reloads, tasks = files_background_actions
    original = dest / "keep.txt"
    original.write_bytes(b"existing data must remain unchanged")
    original_mode = original.stat().st_mode
    for readonly in (dest, dest.parent):
        # An action offered while writable may still be held by the user
        # when the underlying volume becomes read-only. Do not bypass the
        # living policy gate just because the old popover exists.
        window._readonly_points.clear()
        menu.clear()
        scope["_show_background_menu"](window, object(), 21, 12)
        stale = menu["新建 Excel 表格"]
        window._readonly_points.add(readonly)
        menu.clear()
        window.current_popover = None
        assert window._write_uri() is None
        scope["_show_background_menu"](window, object(), 3, 4)
        assert not menu and window.current_popover is None
        stale()
        assert not tasks and not reloads
        assert list(dest.iterdir()) == [original]
        assert original.read_bytes() == b"existing data must remain unchanged"
        assert original.stat().st_mode == original_mode
