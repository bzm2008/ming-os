"""Run via smoke.sh. No user account, uploads or hardware involved."""
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from PIL import Image, ImageDraw

source = Path(__file__).resolve().parent
installed = Path("/usr/local/lib/ming-os/ming-tools")
sys.path.insert(0, str(installed if (installed / "ui.py").exists() else source))
from ui import Adw, Gio, GLib, Window, style

failures = []


def catch(*error):
    sys.__excepthook__(*error)
    failures.append(str(error[1]))


sys.excepthook = catch


def pump(milliseconds=200):
    loop = GLib.MainLoop()
    GLib.timeout_add(milliseconds, loop.quit)
    loop.run()
    assert not failures, failures


def capture(window, page):
    pump(300)
    width, height = map(int, sys.argv[2].split("x"))
    assert window.get_mapped()
    assert 0 < window.get_width() <= width and 0 < window.get_height() <= height, (
        page, window.get_width(), window.get_height())
    assert window.stack.get_width() > 600 and window.stack.get_height() > 425
    output = os.environ.get("MING_UI_EVIDENCE_DIR")
    if output:
        suffix = "" if width == 1024 else "-1280"
        path = Path(output) / f"tools-{page}{suffix}.png"
        subprocess.run(["import", "-window", "root", str(path)], check=True, timeout=15)


def samples(folder):
    folder.mkdir()
    for i, color in enumerate(("#74b8b6", "#6da9ba", "#63ad97", "#96b3cc", "#688fb6")):
        image = Image.new("RGB", (720, 400), "#e9f4e9")
        draw = ImageDraw.Draw(image)
        x = 390 + i * 36
        draw.ellipse((x, 62, x + 90, 152), fill="#ffbc62")
        draw.polygon([(0, 200), (180, 70), (360, 192), (540, 112), (720, 176), (720, 400), (0, 400)],
                     fill="#bbdbd3")
        draw.polygon([(0, 230), (180, 132), (420, 250), (615, 150), (720, 208), (720, 400), (0, 400)],
                     fill=color)
        draw.rectangle((0, 284, 720, 400), fill="#c6e9de")
        draw.polygon([(0, 216), (275, 310), (0, 375)], fill="#338f7d")
        draw.polygon([(720, 227), (424, 323), (720, 355)], fill="#29756b")
        image.save(folder / f"山间清晨 {i + 1}.png")


def main():
    assert len(sys.argv) == 3 and Path.home() == Path(sys.argv[1]) / "home"
    assert Path(sys.argv[1]).name.startswith("ming-tools-test.")
    assert os.environ.get("GSETTINGS_BACKEND") == "memory"
    base = Path.home() / sys.argv[2]
    base.mkdir()
    os.environ["XDG_DATA_HOME"] = str(base)
    Adw.init()
    app = Adw.Application(application_id="os.ming.ToolsLab", flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.register(None)
    style()
    win = Window(app)
    win.notifications = False
    messages = []
    win.notify = messages.append  # Check feedback without stale toasts hiding later screenshots.
    if sys.argv[2] == "1280x800":
        win.set_default_size(1120, 684)
    win.present()
    pump()
    notes = win.pages["notes"]
    notes.task.set_active(True)
    notes.buffer.set_text("取回修好的相机")
    pump(700)
    assert notes.current["task"]
    notes.done.set_active(True)
    assert notes.current["done"]
    notes.trash.emit("clicked")
    assert notes.current["archived"]
    notes.trash.emit("clicked")
    assert not notes.current["archived"]
    notes.add.emit("clicked")
    notes.buffer.set_text("周末去看日出\n\n提前查好天气，带上保温杯和相机。\n\n六点在车站见，一起坐第一班车。")
    assert notes.flush()
    notes.buffer.insert_at_cursor("测试", -1)
    notes.undo.emit("clicked")
    assert "测试" not in notes.body()
    assert notes.flush()
    notes.search.set_text("相机")
    pump(350)
    assert len(win.db.search(term="相机")) == 2
    notes.search.set_text("")
    pump(500)
    capture(win, "notes")

    sent = []

    def offline(mode, data, ready):
        sent.append((mode, data))
        ready({"username": "离线样例", "revision": "a" * 64} if mode == "account" else {"answer": "样例待办"})

    notes.broker = offline
    notes.buffer.select_range(notes.buffer.get_start_iter(), notes.buffer.get_iter_at_offset(6))
    notes.ai.emit("clicked")
    assert notes.panel.get_visible() and sent == [("account", {})]
    notes.cancel_ai()
    assert not notes.panel.get_visible()
    notes.buffer.select_range(notes.buffer.get_start_iter(), notes.buffer.get_iter_at_offset(6))
    notes.ai.emit("clicked")
    capture(win, "notes-preview")
    notes.panel.get_last_child().get_last_child().emit("clicked")
    assert sent[-1][0] == "send" and "保温杯" not in sent[-1][1]["confirmed"]
    assert sent[-1][1]["revision"] == "a" * 64

    notes.panel.get_last_child().get_last_child().emit("clicked")
    assert len(win.db.search()) == 3 and notes.current["body"] == "样例待办"

    notes.schedule.emit("clicked")
    agenda = win.pages["calendar"]
    assert agenda.selected["id"] == notes.current["id"]
    agenda.add.emit("clicked")
    assert win.db.fetch(notes.current["id"])["due"] is not None
    win.nav["notes"].emit("clicked")
    notes.schedule.emit("clicked")
    agenda.unset.emit("clicked")
    assert win.db.fetch(notes.current["id"])["due"] is None
    tomorrow = datetime.now() + timedelta(days=1)
    agenda.calendar.select_day(GLib.DateTime.new_from_unix_local(int(tomorrow.timestamp())))
    agenda.title.set_text("整理周末照片")
    agenda.hour.set_value(18)
    agenda.minute.set_value(30)
    agenda.add.emit("clicked")
    assert len(win.db.month(tomorrow.date())) == 1
    capture(win, "calendar")
    win.db.create("过期提醒样例", due=int(time.time()) - 60)
    win.next_check = 0
    win.tick()
    assert not win.db.collect_due(time.time())
    assert "1 项日历提醒" in messages[-1] and "过期提醒样例" not in messages[-1]

    folder = base / "图片"
    samples(folder)
    win.navigate("photos", [folder])
    photos = win.pages["photos"]
    for _ in range(40):
        pump(80)
        if photos.picture.get_paintable():
            break
    assert len(photos.files) == 5 and photos.picture.get_paintable()
    photos.right.emit("clicked")
    pump(300)
    assert photos.index == 1 and photos.picture.get_paintable()
    capture(win, "photos")
    photos.rotate_button.emit("clicked")
    pump(300)
    photos.crop.set_selected(1)
    pump(300)
    image = photos.picture.get_paintable()
    assert image and image.get_width() == image.get_height()
    video = base / "本地视频.mp4"
    subtitle = base / "中文字幕.srt"
    video.touch()
    subtitle.touch()
    commands = []
    win.run = lambda args, _: commands.append(args)
    win.navigate("video", [video, subtitle])
    player = win.pages["video"]
    player.play.emit("clicked")
    player.assist.emit("clicked")
    assert "--sub-file=" + str(subtitle) in commands[0]
    assert commands[1] == ["/usr/local/bin/ming-media-assist", str(video)]
    capture(win, "video")
    win.nav["archive"].emit("clicked")
    win.pages["archive"].load([subtitle], True)
    assert commands[2] == ["/usr/bin/file-roller", "--add", str(subtitle)]
    capture(win, "archive")
    win.nav["print"].emit("clicked")
    capture(win, "print")
    win.manager.set_color_scheme(Adw.ColorScheme.FORCE_DARK)
    win.nav["notes"].emit("clicked")
    capture(win, "notes-dark")
    win.close()
    pump()
    assert win.closed and not failures
    print(json.dumps({"application": "ming-tools", "display": sys.argv[2], "pages": list(win.pages),
                      "media_commands": "mocked", "account": "mocked", "status": "passed"}))


if __name__ == "__main__":
    main()
