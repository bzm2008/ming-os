"""Runs only as the ordinary synthetic owner, after actual graphical authentication."""
import hashlib
import json
import os
from pathlib import Path
import pwd
import runpy
import sqlite3
import stat
import subprocess
import sys
import time

PORTABLE = ".local/bin/preservation-notes"
STATE = ".config/preservation-v1.json"
PACKAGE_STATE = ".config/qa-local-deb.json"
POLICY = ".config/ming-os/storage-policy-v1.json"
SETTINGS = ".config/ming/settings.json"
DATABASE = ".local/share/ming-tools/journal.sqlite3"
OLD_CONFIG = ".config/ming/appearance.json"
XFCE_PICTURE = ".local/share/backgrounds/ming-os/custom-wallpaper.png"
SOURCE = "QA Background.png"
FOLDER = "Ming QA/个人资料"
BEFORE = "previous.txt"
AFTER = FOLDER + "/升级后.txt"
DOCUMENTS = (b"Ming QA: preserve this document across both Beta boots.\n", "青岚流光 · created after the first confirmed B login.\n".encode())
NOTES = ("旧版便签 · 保留", "新版已编辑 · 保留")
PINS = (["os.ming.app.files", "os.ming.app.notes", "os.ming.app.settings"],
        ["os.ming.app.settings", "os.ming.app.notes", "os.ming.app.files"])
DESKTOP = ("os.ming.app.files", "os.ming.app.store", "os.ming.app.notes")
GRID = ".config/ming/desktop-grid.json"
MODES = ("split", "classic", "unified")
APP = b'''#!/usr/bin/python3 -I
import json, os, pathlib, sys
p = pathlib.Path.home() / ".config/preservation-v1.json"
if sys.argv[1] in ("A", "B"):
    assert (not p.exists() if sys.argv[1] == "A" else json.loads(p.read_text()) == {"document": "A"})
    tmp = p.with_suffix(".tmp")
    with tmp.open("x") as f:
        os.fchmod(f.fileno(), 0o600)
        json.dump({"document": sys.argv[1]}, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, p)
print(json.loads(p.read_text())["document"])
'''


def picture():
    # A deterministic, solid-colour test pattern, including on XFCE without Pillow.
    import struct
    import zlib

    def chunk(key, data):
        return struct.pack(">I", len(data)) + key + data + struct.pack(">I", zlib.crc32(key + data))

    header = struct.pack(">IIBBBBB", 640, 400, 8, 2, 0, 0, 0)
    pixels = (b"\0" + bytes([33, 88, 91]) * 640) * 400
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b""))


def write(path, body, mode):
    with path.open("xb") as stream:
        os.fchmod(stream.fileno(), mode)
        stream.write(body)
        stream.flush()
        os.fsync(stream.fileno())


def portable(home, phase):
    # Run the same portable program on XFCE, RC3 and release. Also check a
    # system DEB separately: /usr is slot-local, the user's settings are not.
    binary = home / PORTABLE
    if phase == "seed":
        binary.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        write(binary, APP, 0o700)
        (home / FOLDER).parent.mkdir(mode=0o750)
        (home / FOLDER).mkdir(mode=0o700)
        write(home / BEFORE, DOCUMENTS[0], 0o600)
        write(home / SOURCE, picture(), 0o600)
    assert binary.read_bytes() == APP and binary.resolve() == binary

    def app(arg):
        return subprocess.check_output([binary, arg], timeout=8).strip()

    if phase == "seed":
        assert app("A") == b"A"
    if phase == "upgraded":
        assert app("read") == b"A"
        write(home / AFTER, DOCUMENTS[1], 0o640)
        assert app("B") == b"B"
    edited = phase in ("upgraded", "returned", "persisted")
    assert app("read") == (b"B" if edited else b"A")
    assert (home / BEFORE).read_bytes() == DOCUMENTS[0]
    if edited:
        assert (home / AFTER).read_bytes() == DOCUMENTS[1]

    package = "ming-preservation-local"
    executable = Path("/usr/bin") / package
    query = subprocess.run(["dpkg-query", "-W", "-f=${Status}", package],
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=8)
    if phase in ("upgraded", "persisted"):
        assert query.returncode == 1 and not executable.exists()
    else:
        assert query.returncode == 0 and query.stdout == b"install ok installed"
        assert subprocess.check_output([executable, phase], timeout=6) == b"local-deb-ok\n"
    assert (home / PACKAGE_STATE).read_bytes() == b'{"view":"private"}\n'


def legacy(home, phase):
    # Use the original installed reader and importer. No Ming 27 code writes
    # the old format. XFCE does not implement the newer native Notes editor.
    settings = runpy.run_path("/usr/local/bin/ming-appearance-control")
    if phase == "seed":
        config = settings["load_config"]()
        config["wallpaper"] = settings["copy_wallpaper"](home / SOURCE)
        settings["save_config"](config, save_last_good=True)
    assert settings["load_config"]()["wallpaper"] == str(home / XFCE_PICTURE)
    assert (home / XFCE_PICTURE).read_bytes() == (home / SOURCE).read_bytes()
    if phase == "returned":
        db = sqlite3.connect((home / DATABASE).as_uri() + "?mode=ro&immutable=1", uri=True)
        try:
            assert db.execute("PRAGMA quick_check").fetchone() == ("ok",)
            assert db.execute("SELECT body, done FROM entries WHERE body=?", (NOTES[1],)).fetchall() == [(NOTES[1], 1)]
        finally:
            db.close()


SETTINGS_ENTRY = Path("/usr/local/bin/ming-settings")
SETTINGS_MODULE = "ming_preservation_settings"


def installed_settings():
    # PyGObject derives registered GType names from Python module names.
    # runpy's default <run_path> contains forbidden characters. Use the
    # shipped script with a legal name that does not trigger its main loop.
    path = SETTINGS_ENTRY
    info = path.lstat()
    assert (stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022
            and info.st_mode & 0o001 and path.resolve(strict=True) == path)
    print("PRESERVE_SETTINGS_ENTRY", flush=True)
    settings = runpy.run_path(str(path), run_name=SETTINGS_MODULE)
    for name in ("MingSettings", "MingSettingsApp"):
        assert settings[name].__module__ == SETTINGS_MODULE
        assert settings[name].__gtype__.name.startswith(SETTINGS_MODULE + "+" + name)
    print("PRESERVE_SETTINGS_TYPES", flush=True)
    return settings


def native(home, phase, from_xfce, *, from_release=False):
    from journal import Journal, data_path
    from ming_shell import desktop_grid, dock_model, dock_settings27, layout27, oobe_launch

    assert data_path() == home / DATABASE and Path(oobe_launch.settings_path()) == home / SETTINGS
    assert not oobe_launch.fresh_install_pending()
    edited = phase in ("upgraded", "returned", "persisted")
    if not from_xfce:
        assert oobe_launch.read_settings()["oobe"]["completed"] is True
    settings = installed_settings()
    if phase == "seed":
        settings["save_native_appearance"]("--wallpaper", str(home / SOURCE))
        dock_settings27.write_dnd(True)
        dock_settings27.write_dock_options({"pinned": PINS[0], "layout": "classic"})
        grid = desktop_grid.Layout(DESKTOP[:2], home / GRID)
        assert grid.place(DESKTOP[2], 2)
    if edited or from_release:
        # Candidate23 imports on selection. Older systems import at the first B login.
        for _ in range(60):
            current = settings["native_appearance"]()
            path = Path(current.get("wallpaper") or "/")
            if path.parent == home / ".local/share/ming/wallpapers":
                break
            time.sleep(.5)
        else:
            raise TimeoutError("no imported background")
        assert path.stem == hashlib.sha256(path.read_bytes()).hexdigest()
        from PIL import Image
        with Image.open(path) as image:
            assert image.size == (640, 400) and image.getpixel((36, 75)) == (33, 88, 91)
    else:
        assert settings["native_appearance"]()["wallpaper"] == str(home / SOURCE)

    print("PRESERVE_BACKGROUND_READ", flush=True)

    def read_back(index):
        data = oobe_launch.read_settings()
        assert data["notifications"]["dnd"] is True
        assert layout27.layout_name(data["dock"]) == ("classic", "unified")[int(index)]
        assert [key for key, value in dock_model.normalize_pinned(data["dock"]["pinned"])] == PINS[index]
        grid = desktop_grid.Layout(path=home / GRID)
        assert not grid.read_only
        assert tuple((tile.apps, tile.slot) for tile in grid.tiles) == tuple(((app,), i) for i, app in enumerate(DESKTOP))
        match, = db.search(term=NOTES[index])
        row = db.fetch(match["id"])
        assert row["body"] == NOTES[index] and row["done"] == int(index)
        assert row["revision"] == index+1 and row["task"] == 1
        assert db.db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        return row

    db = Journal(data_path())
    try:
        if phase == "seed":
            db.create(NOTES[0], task=True)
        if phase == "upgraded":
            if from_xfce:
                row = db.create(NOTES[1], task=True)
                db.change(row, done=True)
                dock_settings27.write_dnd(True)
                grid = desktop_grid.Layout(DESKTOP[:2], home / GRID)
                assert grid.place(DESKTOP[2], 2)
            else:
                db.change(read_back(0), body=NOTES[1], done=True)
            settings["save_native_appearance"]("--wallpaper-fit", "contain")
            # Exercise each real layout with the shipped writer and reader.
            for mode in MODES:
                dock_settings27.write_dock_options({"layout": mode, "pinned": PINS[1]})
                assert layout27.layout_name(oobe_launch.read_settings()["dock"]) == mode
                time.sleep(.6)
        read_back(int(edited))
    finally:
        db.db.close()

    print("PRESERVE_JOURNAL_DOCK_READ", flush=True)
    if edited:
        assert settings["native_appearance"]().get("wallpaper_fit", oobe_launch.read_settings()["appearance"]["wallpaper_fit"]) == "contain"
    if phase in ("upgraded", "persisted"):
        import ming_storage_disks as disks
        import ming_storage_routes as routes
        report = disks.snapshot()
        usb, = [disk for disk in report.disks if disk["transport"] == "usb" and disk["removable"]]
        assert usb["size"] == 128*1024**2
        formats = {v["filesystem"] for v in report.volumes if v["disk"] == usb["path"]}
        assert {"ntfs", "vfat"} <= formats
        if phase == "upgraded":
            routes.configure(home, "disable")
        assert (home / POLICY).is_file() and routes.policy(home) == routes.DEFAULT
        assert routes.route(home, "downloads") is None
        assert not routes.targets(home)


def main():
    assert __debug__ and sys.platform == "linux" and sys.flags.isolated and sys.dont_write_bytecode
    assert Path("/sys/class/dmi/id/product_name").read_text().strip() == "MingQAPrevious"
    assert Path("/sys/class/dmi/id/sys_vendor").read_text().strip() == "QEMU"
    assert set(os.listdir("/sys/class/net")) == {"lo"} and not Path("/run/live/medium").exists()
    user = pwd.getpwuid(os.getuid())
    home = Path.home()
    assert 1000 <= os.getuid() == os.geteuid() == home.stat().st_uid < 60000
    assert user.pw_name == "mingtester" and home == home.resolve(strict=True) == Path("/home/mingtester")
    assert (home / ".config/ming-os/oobe-account-done").read_bytes() == b"configured\n"
    phase, baseline = sys.argv[1:]
    assert phase in ("seed", "recovered", "upgraded", "returned", "persisted")
    assert baseline in ("preview1", "c04", "release23")
    os.umask(0o027)
    sys.path[:0] = ["/usr/local/lib/ming-os/ming-tools", "/usr/lib/ming-os", "/usr/local/lib/ming-os", "/usr/local/bin"]
    os.chdir(home)  # The root-owned observer directory is intentionally inaccessible.
    portable(home, phase)
    print("PRESERVE_PORTABLE_READ", flush=True)
    if baseline == "preview1" and phase not in ("upgraded", "persisted"):
        legacy(home, phase)
    else:
        native(home, phase, baseline == "preview1", from_release=baseline == "release23")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # No exception text, environment, account, user data or raw traceback.
        import traceback
        frames = traceback.extract_tb(exc.__traceback__)
        locations = [item.lineno for item in frames if item.filename == "<stdin>"]
        kind = type(exc).__name__
        if kind not in ("AssertionError", "ImportError", "ModuleNotFoundError", "PermissionError",
                        "FileNotFoundError", "OSError", "TimeoutError", "ValueError", "TypeError",
                        "RuntimeError", "KeyError", "IndexError", "AttributeError", "CalledProcessError"):
            kind = "other"
        for item in frames:
            if item.filename == str(SETTINGS_ENTRY):
                print("PRESERVE_SETTINGS_LINE_" + str(item.lineno), flush=True)
        print("PRESERVE_USER_FAILURE_" + kind + "_" + "_".join(map(str, locations)), flush=True)
        raise
