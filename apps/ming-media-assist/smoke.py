"""Run via smoke.sh. Test the editor, actual local decoding and mocked cloud dialogs."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

installed = Path("/usr/local/lib/ming-os/ming-media-assist")
sys.path.insert(0, str(installed if (installed / "main.py").is_file() else Path(__file__).resolve().parent))
import main
from main import Adw, Gio, GLib, Gtk, media


failures = []


def catch(*error):
    sys.__excepthook__(*error)
    failures.append(str(error[1]))


sys.excepthook = catch


def pump(milliseconds=180):
    loop = GLib.MainLoop()
    GLib.timeout_add(milliseconds, loop.quit)
    loop.run()
    assert not failures, failures


def settle(window):
    for _ in range(80):
        pump(100)
        if window.job is None:
            break
    pump(400)
    assert not window.job, window.status.get_text()
    assert window.get_mapped() and 0 < window.get_width() <= 1024 and 0 < window.get_height() <= 768
    assert window.pages.get_height() >= 120 and window.pages.get_width() > 500


def capture(window, name):
    settle(window)
    output = os.environ.get("MING_UI_EVIDENCE_DIR")
    if output:
        display = re.fullmatch(r":([0-9]+)(?:\.0)?", os.environ.get("DISPLAY", ""))
        assert display
        pid = int(Path(f"/tmp/.X{display[1]}-lock").read_text().strip())
        assert Path(f"/proc/{pid}/comm").read_text().strip() == "Xvfb"
        path = str(Path(output) / f"media-assist-{name}.png")
        command = ["scrot", "-o", path] if shutil.which("scrot") else ["import", "-window", "root", path]
        subprocess.run(command, check=True, timeout=12)


def descendants(widget):
    yield widget
    child = widget.get_first_child()
    while child:
        yield from descendants(child)
        child = child.get_next_sibling()


def respond(window, label):
    modal = window.get_visible_dialog()
    assert modal, window.status.get_text()
    control = next(w for w in descendants(modal) if isinstance(w, Gtk.Button) and w.get_label() == label)
    assert control.is_sensitive()
    control.emit("clicked")
    pump(450)
    settle(window)


def run():
    assert len(sys.argv) == 2 and Path.home() == Path(sys.argv[1]) / "home"
    assert Path(sys.argv[1]).name.startswith("ming-media-test.")
    assert os.environ.get("GSETTINGS_BACKEND") == "memory"
    video = Path.home() / "春茶采摘 · 现场记录.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=teal:s=128x96:r=10",
                    "-f", "lavfi", "-i", "anullsrc=mono:r=16000", "-t", "40", "-c:v", "mpeg4",
                    "-c:a", "aac", str(video)], check=True, timeout=25)
    original = video.read_bytes()
    video.chmod(0o400)
    sent = []
    revision = "a" * 64

    def fake(kind, stop, data=None):
        if kind == "account":
            assert data is None
            return {"username": "离线测试", "revision": revision}
        assert data[:64] == revision.encode() and video.name.encode() not in data
        sent.append((kind, data[64:]))
        if kind == "speech":
            media.validate_wav(data[64:])
            return {"answer": "采摘时，轻轻提起一芽两叶，保持叶片完整。"}
        assert kind == "summary"
        return {"answer": "章节\n00:00:08  春茶的采摘手法\n\n摘要\n轻提一芽两叶，避免损伤叶片。"}

    main.broker = fake
    Adw.init()
    app = Adw.Application(application_id="os.ming.MediaAssistLab", flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.register(None)
    window = main.Window(app)
    window.present()
    settle(window)
    assert not window.transcribe.get_sensitive()
    window.insert.emit("clicked")
    assert "-->" in main.contents(window.buffer())
    window.undo.emit("clicked")
    assert not main.contents(window.buffer()) and not sent
    window.load(video, 1500, 39000)
    settle(window)
    assert window.interval() == (1500, 31500), window.status.get_text()
    window.forward.emit("clicked")
    assert window.interval() == (31500, 39000)
    window.start.set_value(8)
    window.end.set_value(16)
    window.buffer().set_text("1\n00:00:01,500 --> 00:00:07,500\n清晨进茶园前，先等叶尖的露水散去。")
    capture(window, "editor")
    window.transcribe.emit("clicked")
    capture(window, "consent")
    modal = window.get_visible_dialog()
    assert modal and "256,044" in modal.get_body(), window.status.get_text()
    assert not sent
    modal.close()
    pump(450)
    assert not sent and not window.get_visible_dialog()
    window.transcribe.emit("clicked")
    settle(window)
    respond(window, "确认发送")
    assert len(sent) == 1 and sent[0][0] == "speech"
    assert "一芽两叶" not in main.contents(window.buffer())
    capture(window, "compare")
    respond(window, "追加字幕")
    srt = main.contents(window.buffer())
    assert "一芽两叶" in srt and "00:00:08,000" in srt
    result = media.export(Path.home() / "副本.srt", srt, ".srt")
    assert media.read_srt(result).strip() == srt
    buf = window.buffer()
    selected = srt.split("\n\n")[-1]
    buf.select_range(buf.get_iter_at_offset(srt.index(selected)), buf.get_end_iter())
    window.summarize.emit("clicked")
    settle(window)
    assert len(sent) == 1
    respond(window, "确认发送")
    assert sent[1] == ("summary", selected.encode()) and len(sent) == 2
    respond(window, "使用结果")
    capture(window, "summary")
    assert "采摘手法" in main.contents(window.buffer())
    window.undo.emit("clicked")
    assert not main.contents(window.buffer())
    assert video.read_bytes() == original
    window.finish()
    pump()
    print("media-assist: synthetic MP4, bounded WAV consent, text selection, result review, export, undo OK")


if __name__ == "__main__":
    run()
