"""Fixed synthetic fixtures for an offline, disposable Ming QA guest only."""
import ctypes
import os
from pathlib import Path
import select
import signal
import stat
import struct
import sys
import time


DOC = b"Ming QA: preserve this document across both Beta boots.\n"
FOLDER = "Ming QA/个人资料"
SECOND = FOLDER + "/升级后.txt"
AFTER = "青岚流光 · created after the first confirmed B login.\n".encode()
NOTES = ("旧版便签 · 保留", "新版已编辑 · 保留")
PINS = (["os.ming.app.files", "os.ming.app.notes", "os.ming.app.settings"],
        ["os.ming.app.settings", "os.ming.app.notes", "os.ming.app.files"])
GRID = ".config/ming/desktop-grid.json"
DESKTOP = ("os.ming.app.files", "os.ming.app.store", "os.ming.app.notes")
DATABASE = ".local/share/ming-tools/journal.sqlite3"
SETTINGS = ".config/ming/settings.json"
ACCOUNT = ".config/ming-os/oobe-account-done"


def observe_oobe():
    """Catch even a short-lived exec. No changes to the launcher or shell."""
    assert os.geteuid() == 0
    libc = ctypes.CDLL(None, use_errno=True)
    fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
    assert fd >= 0
    opened = 0x20  # IN_OPEN, including opening the executable script.
    watch = libc.inotify_add_watch(fd, b"/usr/bin/ming-oobe", opened)
    assert watch >= 0
    stopping = False

    def stop(*_):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    print("PREVIOUS_WATCH_READY", flush=True)
    deadline = time.monotonic() + 360
    while time.monotonic() < deadline:
        if select.select([fd], [], [], .2)[0]:
            # Watching one file, never a directory. Fail on queue overflow,
            # invalidation, or any error instead of reporting a clean run.
            for wd, mask, _, length in struct.iter_unpack("iIII", os.read(fd, 65536)):
                assert (wd, mask, length) == (watch, opened, 0)
                print("PREVIOUS_OOBE_OPEN", flush=True)
        elif stopping:
            print("PREVIOUS_WATCH_END", flush=True)
            return
    raise RuntimeError("guest did not shut down in time")


def new_file(path, body, mode):
    with path.open("xb") as stream:
        stream.write(body)
        os.fchmod(stream.fileno(), mode)
        os.fsync(stream.fileno())


def exercise(home, phase):
    """Use the installed app's reader and writer under the desktop UID."""
    from journal import Journal, data_path
    from ming_shell import desktop_grid, dock_model, dock_settings27, oobe_launch

    assert phase in ("seed", "recovered", "upgraded", "returned", "persisted")
    assert home == Path.home() == home.resolve(strict=True)
    assert home.stat().st_uid == os.geteuid()
    assert Path(oobe_launch.settings_path()) == home / SETTINGS
    assert data_path() == home / DATABASE
    assert (home / ACCOUNT).read_bytes() == b"configured\n"
    assert oobe_launch.read_settings()["oobe"]["completed"] is True
    folder = home / FOLDER
    if phase == "seed":
        folder.parent.mkdir(mode=0o750)
        folder.mkdir(mode=0o700)
        new_file(home / "previous.txt", DOC, 0o600)
        grid = desktop_grid.Layout(DESKTOP[:2], home / GRID)
        assert grid.place(DESKTOP[2], 2)
    assert (home / "previous.txt").read_bytes() == DOC
    assert folder.resolve(strict=True) == folder
    assert stat.S_ISDIR(folder.lstat().st_mode)
    if phase != "seed":
        assert data_path().is_file()
    db = Journal(data_path())

    def read_back(index):
        settings = oobe_launch.read_settings()
        assert settings["oobe"]["completed"] is True
        assert settings["notifications"]["dnd"] is True
        # A missing layout must fail. Do not fall back to the default tiles.
        grid = desktop_grid.Layout(path=home / GRID)
        assert not grid.read_only
        assert tuple(tile.apps for tile in grid.tiles) == tuple((app,) for app in DESKTOP)
        assert tuple(tile.slot for tile in grid.tiles) == (0, 1, 2)
        pins = dock_model.normalize_pinned(settings["dock"]["pinned"])
        assert [key for key, _ in pins] == PINS[index]
        match, = db.search(term=NOTES[index])
        row = db.fetch(match["id"])
        assert row["body"] == NOTES[index] and row["revision"] == index + 1
        assert row["task"] == 1 and row["done"] == index and row["archived"] == 0
        assert db.db.execute("PRAGMA quick_check").fetchall()[0][0] == "ok"
        assert sorted(p.name for p in folder.iterdir()) == ([Path(SECOND).name] if index else [])
        if index:
            assert (home / SECOND).read_bytes() == AFTER
        return row

    try:
        if phase == "seed":
            assert not db.search(term=NOTES[0])
            db.create(NOTES[0], task=True)
            dock_settings27.write_dnd(True)
            dock_settings27.write_dock_option("pinned", PINS[0])
        if phase == "upgraded":
            row = read_back(0)
            new_file(home / SECOND, AFTER, 0o640)
            db.change(row, body=NOTES[1], done=True)
            dock_settings27.write_dock_option("pinned", PINS[1])
        read_back(int(phase in ("upgraded", "returned", "persisted")))
    finally:
        db.db.close()


if __name__ == "__main__":
    assert __debug__ and sys.platform == "linux"
    assert Path("/sys/class/dmi/id/product_name").read_text().strip() == "MingQAPrevious"
    assert Path("/sys/class/dmi/id/sys_vendor").read_text().strip() == "QEMU"
    assert not Path("/run/live/medium").exists() and "boot=live" not in Path("/proc/cmdline").read_text().split()
    assert set(os.listdir("/sys/class/net")) == {"lo"}
    if sys.argv[1] == "watch":
        observe_oobe()
    else:
        import pwd
        user = pwd.getpwuid(os.getuid())
        assert user.pw_name == "mingtester" and 1000 <= user.pw_uid < 60000
        assert user.pw_gid == os.getgid() and user.pw_dir == "/home/mingtester"
        os.umask(0o027)
        sys.path[:0] = ["/usr/local/lib/ming-os/ming-tools", "/usr/lib/ming-os"]
        exercise(Path(user.pw_dir), sys.argv[1])
