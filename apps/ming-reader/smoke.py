"""Display the installed reader, exercise real PDF APIs and fake only the AI transport."""
import json
import os
from pathlib import Path
import subprocess
import sys

from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas

installed = Path("/usr/local/lib/ming-os/ming-reader")
sys.path.insert(0, str(installed if (installed / "main.py").exists() else Path(__file__).resolve().parent))
import main
from main import Adw, GLib, Gio, Gtk, Poppler


failures = []


def catch(*error):
    sys.__excepthook__(*error)
    failures.append(str(error[1]))


sys.excepthook = catch


def pump(ms=200):
    loop = GLib.MainLoop()
    GLib.timeout_add(ms, loop.quit)
    loop.run()
    assert not failures, failures


def capture(window, name):
    pump(350)
    assert window.get_mapped() and 0 < window.get_width() <= 1024 and 0 < window.get_height() <= 768
    output = os.environ.get("MING_UI_EVIDENCE_DIR")
    if output:
        subprocess.run(["import", "-window", "root", str(Path(output) / (name + ".png"))],
                       check=True, timeout=15)


def fixture(path):
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    pdf = canvas.Canvas(str(path), pagesize=(600, 790))
    for page, title, english in [(1, "云雾中的茶山", "A morning walk"), (2, "山脊的风", "Ridge trail")]:
        pdf.setFillColorRGB(0.04, 0.41, 0.34)
        pdf.setFont("Helvetica-Bold", 11)
        pdf.drawString(48, 742, "FIELD NOTES     /     0" + str(page))
        pdf.setFont("STSong-Light", 30)
        pdf.drawString(48, 684, title)
        pdf.setFillColorRGB(0.24, 0.38, 0.34)
        pdf.setFont("Helvetica", 13)
        pdf.drawString(48, 658, english)
        pdf.setFillColorRGB(0.88, 0.95, 0.95)
        pdf.rect(48, 440, 504, 186, stroke=0, fill=1)
        pdf.setFillColorRGB(1, 0.82, 0.55)
        pdf.circle(430, 578, 23, stroke=0, fill=1)
        for i, color in enumerate([(0.66, 0.85, 0.81), (0.35, 0.69, 0.62), (0.11, 0.49, 0.43)]):
            pdf.setFillColorRGB(*color)
            ridge = pdf.beginPath()
            ridge.moveTo(48, 440)
            ridge.lineTo(48, 508 + i * 3)
            ridge.curveTo(160, 638 - i * 47, 203, 626 - i * 88, 316, 526 - i * 34)
            ridge.curveTo(430, 481 - i * 15, 489, 580 - i * 27, 552, 590 - i * 42)
            ridge.lineTo(552, 440)
            ridge.close()
            pdf.drawPath(ridge, fill=1, stroke=0)
        pdf.setFillColorRGB(0.10, 0.24, 0.22)
        pdf.setFont("STSong-Light", 15)
        pdf.drawString(48, 398, "沿着石阶往上走，露水从茶叶的尖端落下来。")
        pdf.drawString(48, 370, "回头时，刚才经过的村子已经藏进了云里。")
        pdf.setFont("Helvetica", 11)
        pdf.drawString(48, 48, "Tea garden    /    Morning light")
        pdf.showPage()
    pdf.save()


def descendants(widget):
    yield widget
    child = widget.get_first_child()
    while child:
        yield from descendants(child)
        child = child.get_next_sibling()


def click(window, title):
    button = next(w for w in descendants(window.detail) if isinstance(w, Gtk.Button) and w.get_label() == title)
    assert button.get_sensitive()
    button.emit("clicked")
    pump()


def run():
    assert len(sys.argv) == 2 and Path.home() == Path(sys.argv[1]) / "home"
    assert Path(sys.argv[1]).name.startswith("ming-reader-test.")
    assert os.environ["GSETTINGS_BACKEND"] == "memory"
    sample = Path.home() / "山间手记 01.pdf"
    fixture(sample)
    original = sample.read_bytes()
    sample.chmod(0o400)
    Adw.init()
    app = Adw.Application(application_id="os.ming.ReaderTest", flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.register(None)
    main.style()
    window = main.Window(app)
    window.present()
    capture(window, "reader-home")
    main.open_windows(app, [str(sample), sample.as_uri()], window)
    for _ in range(60):
        pump(100)
        if not any(w.busy for w in app.get_windows()):
            break
    assert len(app.get_windows()) == 2
    for w in app.get_windows():
        assert w.document and w.count == 2 and w.number == 1, w.hint.get_text()
        if w is not window:
            w.close()
    window.present()
    capture(window, "reader")
    assert window.sheet.get_width() > 500 and window.scale > 0
    window.next.emit("clicked")
    assert window.number == 2
    window.jump.set_text("1")
    window.jump.emit("activate")
    assert window.number == 1
    window.adjust_zoom(-1)
    assert window.zoom is not None
    window.set_zoom(None)
    window.toggle_find()
    window.query.set_text("Ridge trail")
    window.query.emit("activate")
    pump(500)
    assert window.number == 2 and window.hits and not window.find_job
    window.toggle_find()
    window.edit_note()
    note = "风从山谷吹来，适合在这里记录云层的变化。"
    view = next(w for w in descendants(window.detail) if isinstance(w, Gtk.TextView))
    view.get_buffer().set_text(note)
    click(window, "保存到本机")
    assert window.notes.notes == {2: note}
    assert main.reader.Notebook(window.notes.path.stem, 2).notes == {2: note}
    capture(window, "reader-notes")
    window.theme.set_color_scheme(Adw.ColorScheme.FORCE_DARK)
    capture(window, "reader-dark")
    window.theme.set_color_scheme(Adw.ColorScheme.FORCE_LIGHT)
    window.edit_note()
    click(window, "删除批注")
    assert not window.notes.notes
    window.undo.emit("clicked")
    assert window.notes.notes == {2: note}
    # Real GTK print rendering into an isolated file, without enumerating a physical printer.
    exported = Path.home() / "打印测试.pdf"
    job = main.print_job(window.document, 2, "Print test")
    job.set_export_filename(str(exported))
    result = job.run(Gtk.PrintOperationAction.EXPORT, window)
    assert result == Gtk.PrintOperationResult.APPLY and not job.page_failed
    printed = Poppler.Document.new_from_file(exported.as_uri(), None)
    assert printed.get_n_pages() == 2
    assert "Ridge" in printed.get_page(1).get_text() and note not in printed.get_page(1).get_text()

    calls = []
    selection = "Ridge trail"

    def local_client(mode, data, done):
        calls.append(mode)
        if mode == "account":
            assert not data
            done({"username": "本机测试", "revision": "a" * 64})
        else:
            assert mode == "send" and data["confirmed"] == main.summary.preview(selection)
            assert note not in data["confirmed"] and sample.name not in data["confirmed"]
            done({"answer": "测试摘要"})

    window.broker = local_client
    window.extract.emit("clicked")
    assert window.detail and not calls
    window.back()
    window.select_text(selection)
    click(window, "AI 提取要点")
    assert calls == ["account"]
    capture(window, "reader-preview")
    click(window, "返回选段")
    assert calls == ["account"]
    click(window, "AI 提取要点")
    click(window, "确认联网发送")
    assert calls == ["account", "account", "send"]
    click(window, "添加到批注草稿")
    assert window.notes.notes == {2: note}
    click(window, "保存到本机")
    assert "测试摘要" in window.notes.notes[2]
    window.revert()
    assert window.notes.notes == {2: note}
    assert sample.read_bytes() == original
    window.close()
    pump()
    print(json.dumps({"reader": "ok", "print": "two-page GTK export", "ai": "mock transport only",
                      "sample_unchanged": True, "display": "1024x768"}))


if __name__ == "__main__":
    run()
