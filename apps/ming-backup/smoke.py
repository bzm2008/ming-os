"""Exercise the actual GTK buttons against synthetic fixtures; invoke via smoke.sh."""
import json
import os
from pathlib import Path
import subprocess
import sys

installed = Path("/usr/local/lib/ming-os/ming-backup")
source = installed if (installed / "backup_ui.py").exists() else Path(__file__).resolve().parent
sys.path.insert(0, str(source))
from backup_ui import Adw, GLib, Gio, Window, style

errors = []
evidence = os.environ.get("MING_UI_EVIDENCE_DIR")


def catch(*exc):
    sys.__excepthook__(*exc)
    errors.append(str(exc[1]))


sys.excepthook = catch


def pump(ms=160):
    loop = GLib.MainLoop()
    GLib.timeout_add(ms, loop.quit)
    loop.run()
    assert not errors, errors


def capture(window, name):
    pump(380)
    assert window.get_mapped() and 0 < window.get_width() <= 1024
    assert 0 < window.get_height() <= 768
    assert window.body.get_width() > 450 and window.action.get_mapped()
    if evidence:
        subprocess.run(["import", "-window", "root", str(Path(evidence) / (name + ".png"))],
                       check=True, timeout=15)


def click(window, stage, *, error=False):
    assert window.action.get_sensitive() and not window.busy
    window.action.emit("clicked")
    for _ in range(100):
        pump(100)
        if not window.busy:
            break
    assert not window.busy and bool(window.failure) == error, window.failure
    assert window.stage == stage, window.stage


def select(window, src, dst):
    window.source = src
    window.destination = dst
    window.setup()
    pump()


def main():
    assert len(sys.argv) == 2 and Path.home() == Path(sys.argv[1]) / "home"
    assert Path(sys.argv[1]).name.startswith("ming-backup-test.")
    assert os.environ.get("GSETTINGS_BACKEND") == "memory"
    profile = Path.home() / "Windows/Users/小明"
    docs = profile / "Documents"
    destination = Path.home() / "移动硬盘"
    for folder in ("Documents", "Desktop", "Pictures", "Favorites", "Downloads"):
        (profile / folder).mkdir(parents=True, exist_ok=True)
    destination.mkdir()
    (docs / "春游计划.txt").write_text("周五出发\n")
    (docs / "预算表.csv").write_text("项目,金额\n门票,120\n")
    (profile / "Desktop/待办.txt").write_text("记得带水")
    (profile / "Pictures/照片索引.txt").write_text("故宫")
    (profile / "Downloads/Photoshop.exe").write_bytes(b"inert synthetic name")
    (profile / "Favorites/示例.url").write_text("[InternetShortcut]\nURL=https://example.invalid/\n")
    (destination / "恢复的文件").mkdir()
    original = destination / "恢复的文件/春游计划.txt"
    original.write_text("原始文件")
    Adw.init()
    app = Adw.Application(application_id="os.ming.BackupLab", flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.register(None)
    style()
    window = Window(app, "backup")
    window.present()
    pump(470)
    assert not window.action.get_sensitive()
    select(window, docs, destination)
    capture(window, "backup")
    click(window, "review")
    archive = window.plan.output
    assert not archive.exists() and len(window.plan.entries) == 2
    click(window, "done")
    assert archive.is_file()
    window.tabs["restore"].set_active(True)
    select(window, archive, destination)
    click(window, "review")
    assert window.plan.collision
    capture(window, "backup-restore")
    click(window, "done")
    assert original.read_text() == "原始文件"
    assert (window.plan.output / "春游计划.txt").read_bytes() == (docs / "春游计划.txt").read_bytes()
    bad = destination / "不完整的备份.zip"
    bad.write_bytes(archive.read_bytes()[:30])
    window.back.emit("clicked")
    select(window, bad, destination)
    click(window, "setup", error=True)
    assert window.status.get_visible()
    capture(window, "backup-error")
    window.tabs["migrate"].set_active(True)
    select(window, profile, destination)
    window.checks["software"].set_active(True)
    capture(window, "migrate")
    click(window, "review")
    assert any("GIMP" in text for text in window.plan.notes)
    window.theme.set_color_scheme(Adw.ColorScheme.FORCE_DARK)
    pump(500)
    capture(window, "migrate-preview")
    click(window, "done")
    output = window.plan.output
    assert "example.invalid" in (output / "网页书签.html").read_text()
    assert "GIMP" in (output / "软件建议.txt").read_text()
    assert not list(output.rglob("*.exe"))
    capture(window, "migrate-done")
    result = {"scope": "GTK 4, Xvfb 1024x768, generated fixtures only",
              "files_restored": 2, "files_imported": len(window.plan.entries),
              "conflict_preserved": True, "truncated_archive_rejected": True}
    window.close()
    pump()
    if evidence:
        (Path(evidence) / "backup-smoke.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
