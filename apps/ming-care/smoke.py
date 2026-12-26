"""Run from smoke.sh. Exercises native pages without touching the signed-in user's data."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import threading

source = Path(__file__).resolve().parent
installed = Path("/usr/local/lib/ming-os/ming-care")
sys.path.insert(0, str(installed if (installed / "ui.py").exists() else source))
import ui
from ui import Adw, GLib, Gio, Gtk, control, storage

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
    for _ in range(60):
        pump(150)
        if not window.busy:
            break
    assert not window.busy and not window.errors, window.errors
    pump(260)
    assert window.get_mapped() and 0 < window.get_width() <= 1024 and 0 < window.get_height() <= 768
    assert window.body.get_width() > 400


def capture(window, name):
    settle(window)
    output = os.environ.get("MING_UI_EVIDENCE_DIR")
    if output:
        subprocess.run(["import", "-window", "root", str(Path(output) / (name + ".png"))],
                       check=True, timeout=15)


def descendants(parent):
    yield parent
    child = parent.get_first_child()
    while child:
        yield from descendants(child)
        child = child.get_next_sibling()


def labels(parent):
    return (node.get_text() for node in descendants(parent) if isinstance(node, Gtk.Label))


def click(parent, label):
    button = next(node for node in descendants(parent)
                  if isinstance(node, Gtk.Button) and node.get_label() == label)
    assert button.is_sensitive()
    button.emit("clicked")
    pump(350)


def check_scanner(care):
    """Offline, harmless plain-text rule. No download, auth or real signature database."""
    if not os.access(control.CLAM, os.X_OK):
        return "not installed"
    sample = Path.home() / "本机扫描测试.txt"
    signature = Path.home() / "fixture.ndb"
    marker = b"MING_CARE_PLAIN_TEXT_FIXTURE_123456"
    signature.write_text("MingCare.Fixture:0:*:" + marker.hex() + "\n", encoding="ascii")
    def local_engine(argv, **kwargs):
        return subprocess.Popen([argv[0], "--database=" + str(signature), *argv[1:]], **kwargs)
    sample.write_bytes(b"ordinary text without the marker\n")
    assert not control.scan(Path.home(), sample.name, threading.Event(), local_engine)[1]
    sample.write_bytes(marker + b"\n")
    item, found = control.scan(Path.home(), sample.name, threading.Event(), local_engine)
    assert found.startswith("MingCare.Fixture") and sample.exists()
    key = storage.stage(Path.home(), item)
    assert not sample.exists()
    storage.recover(Path.home(), key, item)
    assert sample.read_bytes() == marker + b"\n"
    folder = Path.home() / "待检查"
    nested = folder / "子目录"
    nested.mkdir(parents=True)
    marked = nested / "无害测试.txt"
    marked.write_bytes(marker + b"\n")
    (folder / "普通文件.txt").write_bytes(b"unmarked document\n")
    (folder / "不跟随链接").symlink_to(sample)
    launches = []

    def batch_engine(argv, **kwargs):
        launches.append(argv)
        assert len(kwargs["pass_fds"]) == 2
        return local_engine(argv, **kwargs)

    result = control.scan_folder(Path.home(), folder.name, threading.Event(), launch=batch_engine)
    assert len(launches) == 1 and result.checked == 2 and result.skipped.total() == 1, result
    assert len(result.matches) == 1 and result.matches[0][1].startswith("MingCare.Fixture"), result
    hit = result.matches[0][0]
    assert Path.home() / hit.path == marked and marked.exists() and sample.exists()
    care.scan_results(folder.name, result)
    capture(care, "care-folder-scan")
    assert result.summary in list(labels(care.body))
    click(care.result, "隔离")
    click(care.get_visible_dialog(), "取消")
    assert marked.exists() and storage.stored_items(Path.home()) == ([], 0)
    click(care.result, "隔离")
    click(care.get_visible_dialog(), "隔离")
    settle(care)
    assert not marked.exists() and sample.exists()
    click(care.result, "恢复")
    click(care.get_visible_dialog(), "恢复")
    settle(care)
    assert marked.read_bytes() == marker + b"\n" and "已恢复" in list(labels(care.result))
    return "single file and folder matched benign rule, skipped link and restored"


def main():
    assert len(sys.argv) == 2 and Path.home() == Path(sys.argv[1]) / "home"
    assert Path(sys.argv[1]).name.startswith("ming-care-test.")
    assert os.environ.get("GSETTINGS_BACKEND") == "memory"
    folder = Path.home() / ".cache/thumbnails/normal"
    folder.mkdir(parents=True, exist_ok=True)
    cache = folder / ("1" * 32 + ".png")
    cache.write_bytes(b"temporary test cache")
    when = time.time() - 10 * 86400
    os.utime(cache, (when, when))
    startup = Path.home() / ".config/autostart"
    startup.mkdir(parents=True, exist_ok=True)
    entry = startup / "fixture.desktop"
    entry.write_text("[Desktop Entry]\nName=测试启动项\nExec=/bin/false\nType=Application\n")
    Adw.init()
    app = Adw.Application(application_id="os.ming.CareLab", flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.register(None)
    ui.style()
    care = ui.Window(app)
    care.present()
    pump(550)
    capture(care, "care")
    assert "快速体检" in list(labels(care.body))
    care.explain()
    pump()
    modal = care.get_visible_dialog()
    assert modal and "智能搜索" in modal.get_heading()
    modal.close()
    pump(350)
    care.nav["cleanup"].emit("clicked")
    settle(care)
    assert "缩略图" in list(labels(care.body))
    assert cache.exists()
    item = storage.cache_preview(Path.home())[0][0]
    care.batch([(None, item)], "移入恢复区")
    pump()
    assert care.get_visible_dialog()
    care.get_visible_dialog().close()
    pump(350)
    assert cache.exists()
    key = storage.stage(Path.home(), item)
    care.nav["vault"].emit("clicked")
    settle(care)
    assert "缩略图" in list(labels(care.body))
    storage.recover(Path.home(), key, item)
    assert cache.read_bytes() == b"temporary test cache"
    care.nav["startup"].emit("clicked")
    settle(care)
    assert "测试启动项" in list(labels(care.body))
    care.nav["devices"].emit("clicked")
    settle(care)
    care.nav["security"].emit("clicked")
    capture(care, "care-security")
    assert "选择文件夹" in list(labels(care.body))
    scanner = check_scanner(care)
    care.notify("已完成界面检查")
    pump()
    care.close()
    pump()
    monitor = ui.Window(app, True)
    monitor.present()
    settle(monitor)
    monitor.nav["processes"].emit("clicked")
    pump(450)
    monitor.live.sample()
    capture(monitor, "monitor")
    own = monitor.live.data.processes[os.getpid()]
    monitor.live.detail(own)
    pump()
    assert monitor.get_visible_dialog()
    monitor.get_visible_dialog().close()
    pump(350)
    monitor.live.search.set_text(str(os.getpid()))
    pump(350)
    assert str(os.getpid()) in list(labels(monitor.body))
    monitor.live.freeze.emit("clicked")
    assert monitor.live.timer is None
    monitor.nav["resources"].emit("clicked")
    pump(450)
    monitor.live.sample()
    capture(monitor, "monitor-resources")
    data = {"scanner": scanner, "test_process_rss_bytes": own.rss, "sample_count": len(monitor.live.history),
            "scope": "native test process including GTK, Xvfb display 1024x768"}
    assert data["sample_count"] > 0
    print(json.dumps(data))
    if os.environ.get("MING_UI_EVIDENCE_DIR"):
        path = Path(os.environ["MING_UI_EVIDENCE_DIR"]) / "care-smoke.json"
        path.write_text(json.dumps(data, indent=2) + "\n")
    monitor.close()
    pump()
    assert not monitor.live.timer and not failures
    print("Ming Care and Monitor smoke passed")


if __name__ == "__main__":
    main()
