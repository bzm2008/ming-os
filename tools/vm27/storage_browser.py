"""One local Firefox download using the shipped desktop file and user defaults."""
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import sqlite3
import stat
import tempfile
import subprocess
import sys
import threading
import time

HOME = Path("/home/mingtester")
ROOT = Path("/mnt/extra/Library")
FOLDER = ROOT / "Ming Downloads"
FILENAME = "StorageCheck.txt"
CONTENT = b"Ming OS 27, disposable Firefox storage fixture.\n" * 16384
BUTTON = (93, 46, 199)
PAGE = f"""<!doctype html>
<meta charset="utf-8">
<title>Storage Dossier</title>
<style>
body {{text-align:center; font:18px sans-serif; margin:74px auto}}
a {{display:inline-block; width:240px; line-height:64px; color:white;
background:rgb{BUTTON}; border-radius:12px; text-decoration:none}}
</style>
<h1>Storage Dossier</h1>
<a download="{FILENAME}" href="/fixture">Download sample</a>
""".encode()


class Sample(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if (self.client_address[0] != "127.0.0.1" or self.headers.get("Host") != self.server.authority
                or "Firefox/" not in self.headers.get("User-Agent", "")):
            self.send_error(403)
            return
        if self.path == "/":
            data = PAGE
            self.send_response(200)
            self.send_header("Content-Type", "text/html;charset=utf-8")
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'")
            self.server.seen.set()
        elif self.path == "/fixture" and self.server.seen.is_set():
            data = CONTENT
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", "attachment; filename=" + FILENAME)
        else:
            self.send_error(404)
            return
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)
        if self.path == "/fixture":
            self.server.sent.set()


def check(ok):
    if not ok:
        raise RuntimeError("unexpected storage browser fixture")


DIAGNOSTIC = HOME / ".qa-storage-browser-diagnostics.json"
LAUNCHER = Path("/usr/local/bin/ming-firefox")
DESKTOP = Path("/usr/share/applications/ming-browser.desktop")
ESR = Path("/usr/lib/firefox-esr")
KEYS = ("desktop_exec", "esr_package", "template", "page_received", "fixture_sent",
        "old_fd_rejected", "existing_export", "fuse_ready", "target_verified",
        "manual_pref", "last_directory", "saved_secondary", "saved_home")


def baseline():
    return dict(dict.fromkeys(KEYS, False), schema=1, portal_version=0, export_state=0, profile_state=0)


def safe_json(report):
    expected = baseline()
    check(report.keys() == expected.keys() and all(type(report[k]) is bool for k in KEYS))
    for key, limit in (("schema", 1), ("portal_version", 99), ("export_state", 12), ("profile_state", 5)):
        check(type(report[key]) is int and 0 <= report[key] <= limit)
    check(report["schema"] == 1)
    return json.dumps(report, sort_keys=True).encode()


def save_report(report):
    # Only entered under the synthetic QEMU guard below. No raw exception
    # text, profile values, URLs, filenames, export IDs or D-Bus addresses.
    data = safe_json(report)
    with tempfile.NamedTemporaryFile(dir=HOME, delete=False) as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
        os.replace(stream.name, DIAGNOSTIC)


def preference_evidence(profile):
    # This reads only the disposable account's existing choice indicators.
    # Never edit, open a private profile, or inject a Firefox preference.
    manual = recent = False
    for script in ("prefs.js", "user.js"):
        location = profile / script
        if not os.path.lexists(location):
            continue
        with os.fdopen(os.open(location, os.O_NOFOLLOW | os.O_RDONLY | os.O_NONBLOCK), "rb") as stream:
            info = os.fstat(stream.fileno())
            check(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.getuid()
                  and info.st_size <= 4 * 1024**2)
            for line in stream:
                manual |= bool(re.match(rb'^user_pref\("browser\.download\.(?:dir|folderList|useDownloadDir)",', line))
                recent |= line.startswith(b'user_pref("browser.download.lastDir",')
    db = profile / "content-prefs.sqlite"
    if os.path.lexists(db):
        info = db.lstat()
        check(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1)
        # Read only the existence of this setting. Do not query sites or
        # setting contents. The immutable connection creates no side files.
        with closing(sqlite3.connect(db.as_uri()+"?mode=ro&immutable=1", uri=True)) as conn:
            recent |= bool(conn.execute(
                "SELECT EXISTS (SELECT 1 FROM settings JOIN prefs ON settings.id=prefs.settingID "
                "WHERE settings.name='browser.download.lastDir')").fetchone()[0])
    return manual, recent


def profile_evidence(report):
    try:
        found = []
        for base in (HOME/".mozilla/firefox", HOME/".config/mozilla/firefox"):
            if not base.is_dir():
                continue
            check(base.resolve(strict=True) == base)
            for node in base.iterdir():
                if (not node.is_symlink() and node.is_dir()
                        and any(os.path.lexists(node / key) for key in ("prefs.js", "user.js", "content-prefs.sqlite"))):
                    found.append(node)
        # No profile on first start is a useful control. Never guess which
        # among multiple previously configured profiles is the active one.
        check(len(found) <= 1)
        manual, recent = preference_evidence(found[0]) if found else (False, False)
        report.update(manual_pref=manual, last_directory=recent,
                      profile_state=1 + int(manual) + 2 * int(recent))
    except (OSError, sqlite3.Error, RuntimeError):
        report["profile_state"] = 5


def installed_evidence(report):
    fields = DESKTOP.read_text().splitlines()
    report["desktop_exec"] = ("Exec=/usr/local/bin/ming-firefox --class ming-browser %U" in fields
                              and not any("--profile" in line for line in fields if line.startswith("Exec=")))
    package = subprocess.check_output(["/usr/bin/dpkg-query", "-W", "-f=${Version}", "firefox-esr"],
                                      universal_newlines=True, timeout=6)
    report["esr_package"] = package.startswith("153.9.") and Path("/usr/bin/firefox-esr").is_file()
    config = ESR / "ming-storage.cfg"
    bootstrap = ESR / "defaults/pref/ming-storage.js"
    report["template"] = (all(p.is_file() and p.lstat().st_uid == 0 and not p.lstat().st_mode & 0o022
                              for p in (LAUNCHER, config, bootstrap))
                          and 'defaultPref("browser.download.dir"' in config.read_text()
                          and "ming-storage.cfg" in bootstrap.read_text())


def existing_alias(portal, dbus):
    # Check the *existing* entry before any diagnostic call to AddFull.
    ident = portal.Lookup(dbus.ByteArray(os.fsencode(FOLDER) + b"\0"), signature="ay", timeout=3)
    if not ident:
        return False
    path, _ = portal.Info(ident, signature="s", timeout=3)
    return bytes(path).rstrip(b"\0") == os.fsencode(FOLDER)


def probe_portal(report):
    # export_state is the last failed stage. Only 12 means a completed
    # export + portal path + identity check. This is a separate replay,
    # not proof of the actual picker choice or a saved file.
    try:
        report["export_state"] = 1
        import dbus
        launcher = runpy.run_path(str(LAUNCHER))
        import ming_storage_routes as routes
        report["export_state"] = 2
        bus = dbus.SessionBus()
        interface = launcher["INTERFACE"]
        obj = bus.get_object(interface, "/org/freedesktop/portal/documents", introspect=False)
        report["export_state"] = 3
        report["portal_version"] = min(99, int(dbus.Interface(obj, "org.freedesktop.DBus.Properties").Get(
            interface, "version", signature="ss", timeout=4)))
        if report["portal_version"] < 4:
            report["export_state"] = 4
            return
        portal = dbus.Interface(obj, interface)
        mount = Path("/run/user") / str(os.getuid()) / "doc"
        report["fuse_ready"] = routes.storage.mounts().get(mount, ("", "", "", ()))[2].startswith("fuse")
        report["export_state"] = 5
        # Do not create a directory to rescue an unsuccessful launcher.
        check(FOLDER.is_dir() and FOLDER.resolve(strict=True) == FOLDER)
        with routes.lease(HOME, "browser", 128 * routes.MIB) as folder:
            check(folder and folder.path == FOLDER and FOLDER.stat().st_dev == ROOT.stat().st_dev)
            report["target_verified"] = True
            try:
                report["existing_export"] = existing_alias(portal, dbus)
            except dbus.DBusException:
                pass
            report["export_state"] = 6
            # Same pinned synthetic directory, identical nonpersistent flags
            # and no recipient. This is the former descriptor, as a control.
            old = os.open(".", os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=folder.directory)
            try:
                check(os.path.samestat(os.fstat(old), os.fstat(folder.directory)))
                portal.AddFull([dbus.types.UnixFd(old)], 9, "", [], signature="ahusas", timeout=4)
            except dbus.DBusException as exc:
                report["old_fd_rejected"] = "invalid fd" in str(exc).lower()
            finally:
                os.close(old)
            report["export_state"] = 7
            try:
                value = launcher["export"](folder, HOME)
            except dbus.DBusException:
                report["export_state"] = 8
                raise
            except (OSError, ValueError):
                report["export_state"] = 9
                raise
            report["export_state"] = 10
            check(re.fullmatch(r"[1-9][0-9]{0,9}/[a-f0-9]{1,16}", value))
            report["export_state"] = 11
            check(report["fuse_ready"] and os.access(mount/value.split("/")[1]/FOLDER.name, os.W_OK))
            report["export_state"] = 12
    except Exception:
        # Keep the failing stage, never serialize foreign exceptions.
        pass


def main():
    check(sys.flags.isolated and os.getuid() == os.geteuid() >= 1000 and Path.home() == HOME)
    check(Path("/run/ming-storage-joined").lstat().st_uid == 0
          and Path("/sys/class/dmi/id/product_name").read_text().strip() == "MingQAStorage"
          and Path("/sys/class/dmi/id/sys_vendor").read_text().strip() == "QEMU"
          and set(os.listdir("/sys/class/net")) == {"lo"} and not Path("/run/live/medium").exists())
    check(ROOT.resolve(strict=True) == ROOT and ROOT.stat().st_dev != HOME.stat().st_dev)
    check(not os.path.lexists(DIAGNOSTIC))
    report = baseline()
    save_report(report)
    installed_evidence(report)
    profile_evidence(report)
    save_report(report)
    state = json.loads(subprocess.check_output(
        ["/usr/local/bin/ming-storage-plan", "status"], timeout=15))
    check(state["pinned"] and state["paths"]["browser"] == str(FOLDER))
    locations = [HOME / name / FILENAME for name in ("Downloads", "下载", "")]
    target = FOLDER / FILENAME
    check(not any(os.path.lexists(p) for p in [target, *locations]))
    with ThreadingHTTPServer(("127.0.0.1", 0), Sample) as server:
        server.authority = "127.0.0.1:" + str(server.server_port)
        server.seen, server.sent = threading.Event(), threading.Event()
        server.timeout = .5
        subprocess.run(["/usr/bin/gio", "launch", "/usr/share/applications/ming-browser.desktop",
                        "http://" + server.authority + "/"], timeout=15, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        end = time.monotonic() + 130
        while not server.sent.is_set() and time.monotonic() < end:
            server.handle_request()
        report.update(page_received=server.seen.is_set(), fixture_sent=server.sent.is_set())
        save_report(report)
        check(server.sent.is_set())
    probe_portal(report)
    save_report(report)
    deadline = time.monotonic() + 60
    while not any(os.path.lexists(p) and p.stat().st_size == len(CONTENT)
                  for p in [target, *locations]) and time.monotonic() < deadline:
        time.sleep(.4)
    report["saved_home"] = any(os.path.lexists(p) for p in locations)
    save_report(report)
    check(target.resolve(strict=True) == target and target.is_file() and target.stat().st_nlink == 1)
    check(target.stat().st_dev == ROOT.stat().st_dev and target.read_bytes() == CONTENT)
    check(not any(os.path.lexists(p) for p in locations))
    report["saved_secondary"] = True
    save_report(report)
    result = dict(loopback=True, firefox_get=True, payload_sha256=hashlib.sha256(CONTENT).hexdigest(),
                  bytes=len(CONTENT), secondary_device=True, original_locations_untouched=True)
    with (HOME/".qa-storage-browser.json").open("x") as stream:
        json.dump(result, stream)
        stream.flush()
        os.fsync(stream.fileno())
    subprocess.run(["/usr/bin/zenity", "--info", "--title=Verified", "--text=Browser storage verified"],
                   timeout=65, check=False)


if __name__ == "__main__":
    main()
