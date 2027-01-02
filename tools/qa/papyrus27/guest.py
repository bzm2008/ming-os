#!/usr/bin/python3
"""Single-file probe, for a disconnected disposable installed Ming OS VM only."""
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from xml.etree import ElementTree
import zipfile

HOME = Path("/home/mingtester")
OUT = HOME / ".cache/ming-papyrus-vm"
APP = Path("/usr/share/ming-papyrus")
QUIET = dict(stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
REPORT = {"schema": 1, "passed": False}


def require(condition):
    if not condition:
        raise RuntimeError("guest condition not met")


def ordinary():
    uid = os.getuid()
    require(uid == os.geteuid() and 1000 <= uid < 60000 and pwd.getpwuid(uid).pw_name == "mingtester"
            and pwd.getpwuid(uid).pw_dir == str(HOME) and set(os.listdir("/sys/class/net")) == {"lo"})
    return uid


def guard(source):
    uid = ordinary()
    dmi = Path("/sys/class/dmi/id")
    require(sys.platform == "linux" and sys.flags.isolated and uid == os.geteuid()
            and uid >= 1000 and pwd.getpwuid(uid).pw_name == "mingtester"
            and Path.home() == HOME == HOME.resolve(strict=True) and HOME.stat().st_uid == uid
            and OUT.parent.resolve(strict=True) == OUT.parent and OUT.parent.stat().st_uid == uid
            and (dmi / "sys_vendor").read_text().strip() == "QEMU"
            and (dmi / "product_name").read_text().strip() in {"MingQAPapyrus", "MingQAWorkspace"}
            and not Path("/run/live/medium").exists() and "boot=live" not in Path("/proc/cmdline").read_text().split()
            and set(os.listdir("/sys/class/net")) == {"lo"} and os.environ.get("DISPLAY")
            and re.fullmatch("[0-9a-f]{40}", source))
    receipt = json.loads(Path("/etc/ming-os-build.json").read_bytes())
    require(receipt["profile"] == "beta-candidate" and receipt["release_eligible"] is True
            and receipt["version"] == "27.0.0-rc.3"
            and receipt["architecture"] == "amd64" and receipt["source_commit"] == source)
    OUT.mkdir(mode=0o700)
    REPORT.update(source_commit=source, offline=True, memory_kib=memory("MemTotal"),
                  ordinary_before=True, product=(dmi / "product_name").read_text().strip())


def memory(key):
    data = Path("/proc/meminfo").read_text()
    return int(re.search(r"^" + key + r":\s+(\d+)", data, re.M).group(1))


def phase(name):
    REPORT["phase"] = name
    stage = OUT / "report.partial"
    stage.write_text(json.dumps(REPORT, ensure_ascii=True, sort_keys=True) + "\n")
    stage.replace(OUT / "report.json")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def checked(*args):
    return subprocess.check_output(args, timeout=6, stdin=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, universal_newlines=True).strip()


def wait(predicate, seconds=40):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            result = predicate()
            if result:
                return result
        except (FileNotFoundError, ProcessLookupError, subprocess.CalledProcessError, zipfile.BadZipFile):
            pass
        time.sleep(.25)
    raise TimeoutError


def focused(wid, group):
    pid = int(checked("xdotool", "getwindowpid", wid))
    require(Path("/proc", str(pid)).stat().st_uid == os.getuid()
            and os.getpgid(pid) == group and Path("/proc", str(pid), "exe").resolve().name == "soffice.bin"
            and checked("xdotool", "getactivewindow") == wid)
    return pid


def screenshot(wid, group):
    import gi
    gi.require_version("Gdk", "3.0")
    gi.require_version("GdkX11", "3.0")
    from gi.repository import Gdk, GdkX11
    display = Gdk.Display.get_default() or Gdk.Display.open(os.environ["DISPLAY"])
    require(display is not None)
    win = GdkX11.X11Window.foreign_new_for_display(display, int(wid))
    require(win and win.get_width() >= 400 and win.get_height() >= 220)
    focused(wid, group)
    image = Gdk.pixbuf_get_from_window(win, 0, 0, win.get_width(), win.get_height())
    focused(wid, group)
    require(image and image.savev(str(OUT / "writer.png"), "png", [], []))
    REPORT["writer_png_sha256"] = digest(OUT / "writer.png")


def office(root, library, files):
    from docx import Document
    prefix = "MingQAPaper" + uuid.uuid4().hex[:10]
    marker = "papyrusverified"
    word = root / (prefix + ".docx")
    odt = word.with_suffix(".odt")
    report = Document()
    report.add_heading("青岚流光", 1)
    report.add_paragraph("Papyrus office fixture")
    report.save(word)
    before = digest(word)
    phase("prepare_odt")
    # The conversion runs under a separate local profile, never the user's or Papyrus's.
    subprocess.run(["/usr/bin/libreoffice", "-env:UserInstallation=" + (root / "convert").as_uri(),
                    "--headless", "--norestore", "--convert-to", "odt", "--outdir", str(root), str(word)],
                   timeout=70, check=True, **QUIET)
    files.inspect(odt)
    original = digest(odt)
    phase("papyrus_launch")
    started = time.monotonic()
    app = subprocess.Popen(["/usr/bin/papyrus-workbench", "ui", "--open", str(odt)],
                           start_new_session=True, **QUIET)
    try:
        def writer():
            for wid in checked("xdotool", "search", "--onlyvisible", "--name", prefix).splitlines():
                pid = int(checked("xdotool", "getwindowpid", wid))
                if (os.getpgid(pid) == app.pid and Path("/proc", str(pid), "exe").resolve().name == "soffice.bin"
                        and Path("/proc", str(pid)).stat().st_uid == os.getuid()):
                    return wid
        wid = wait(writer, 70)
        REPORT["papyrus_to_writer_ms"] = round((time.monotonic() - started) * 1000)
        phase("writer")
        rows = files.recent(library)
        require(len(rows) == 1 and rows[0].file.name.startswith(prefix))
        doc = rows[0]
        require(digest(doc.original) == digest(doc.file) == original)
        subprocess.run(["xdotool", "windowactivate", "--sync", wid], timeout=6, check=True, **QUIET)
        time.sleep(1.5)
        pid = focused(wid, app.pid)
        REPORT["writer_rss_highwater_kib"] = int(re.search(
            r"^VmHWM:\s+(\d+)", Path("/proc", str(pid), "status").read_text(), re.M).group(1))
        phase("edit")
        # Only address the owned test window. Never issue a command against a foreign foreground.
        for action in (("key", "ctrl+Home"), ("type", "--delay", "70", marker), ("key", "ctrl+s")):
            focused(wid, app.pid)
            subprocess.run(["xdotool", *action], timeout=8, check=True, **QUIET)
            time.sleep(.45)

        def saved():
            with zipfile.ZipFile(doc.file) as container:
                text = "".join(ElementTree.fromstring(container.read("content.xml")).itertext())
                return marker in text and "青岚流光" in text and "Papyrus office fixture" in text
        phase("readback")
        wait(saved, 18)
        files.inspect(doc.file)
        published = files.save_as(doc.file, root / "published.odt", expected=files.version(doc.file))
        restored = doc.restore(library)
        require(digest(odt) == digest(restored.file) == digest(doc.original) == original
                and digest(published) == digest(doc.file) != original and digest(word) == before)
        REPORT.update(odt_source_preserved=True, edited_sha256=digest(published), restored=True,
                      available_after_save_kib=memory("MemAvailable"))
        phase("screenshot")
        screenshot(wid, app.pid)
        focused(wid, app.pid)
        subprocess.run(["xdotool", "key", "ctrl+w"], timeout=6, check=True, **QUIET)
    finally:
        # Only the new session started above. No killall, service or system profile changes.
        try:
            os.killpg(app.pid, signal.SIGTERM)
            app.wait(timeout=6)
        except ProcessLookupError:
            pass
        except subprocess.TimeoutExpired:
            os.killpg(app.pid, signal.SIGKILL)
            app.wait(timeout=4)


def pdf(root, files):
    from reportlab.pdfgen.canvas import Canvas
    path = root / "synthetic.pdf"
    canvas = Canvas(str(path), pagesize=(600, 800))
    for n in (1, 2):
        canvas.setFont("Helvetica-Bold", 36)
        canvas.drawString(52, 680, "MING OFFICE 27")
        canvas.setFont("Helvetica", 22)
        canvas.drawString(52, 615, f"Review page {n}")
        canvas.showPage()
    canvas.save()
    before = digest(path)
    phase("pdf")
    part = files.pdf_task(path, root / "extracted.pdf", pages="2", expected=files.version(path))
    combined = files.pdf_task(part, root / "merged.pdf", append=path)
    require(files.inspect(combined)["pages"] == 3)
    note = files.annotate(combined, root / "noted.pdf", 3, "复核文档", files.version(combined))
    require(note.read_bytes().startswith(combined.read_bytes()))
    REPORT.update(pdf_pages=3, incremental_note=True)
    phase("ocr")
    output = files.pdf_task(path, root / "ocr.txt", pages="1", ocr=True)
    require("MING" in output.read_text().upper() and digest(path) == before)
    REPORT["ocr_english_token"] = True


def main():
    os.umask(0o077)
    guard(sys.argv[1])
    def terminate(*_):
        raise TimeoutError("probe deadline")
    signal.signal(signal.SIGTERM, terminate)
    phase("check_installed")
    try:
        for name in ("workbench/documents.py", "workbench/documents_ui.py", "workbench/ui.py"):
            path = APP / name
            require(path.is_file() and path.resolve() == path and path.stat().st_uid == 0)
            REPORT[name.split("/")[-1]] = digest(path)
        sys.path[:0] = [str(APP), str(APP / "vendor")]
        from workbench.core import Library
        from workbench import documents
        with tempfile.TemporaryDirectory(prefix="papyrus-vm-", dir=OUT) as tmp:
            root = Path(tmp)
            # Keep the existing display authorization path only. No credentials are read or recorded.
            env = {key: os.environ[key] for key in ("DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR",
                                                    "DBUS_SESSION_BUS_ADDRESS", "LANG") if key in os.environ}
            env.setdefault("XAUTHORITY", str(HOME / ".Xauthority"))
            os.environ.clear()
            os.environ.update(env, HOME=tmp, PATH="/usr/bin:/bin", XDG_DATA_HOME=str(root / "data"),
                              XDG_CACHE_HOME=str(root / "cache"), XDG_CONFIG_HOME=str(root / "config"),
                              TMPDIR=tmp, GTK_IM_MODULE="gtk-im-context-simple", XMODIFIERS="@im=none",
                              SAL_USE_VCLPLUGIN="gtk3")
            require(checked("gdbus", "call", "--session", "--dest", "org.freedesktop.DBus",
                            "--object-path", "/org/freedesktop/DBus", "--method",
                            "org.freedesktop.DBus.NameHasOwner", "cn.scahub.Papyrus") == "(false,)")
            library = Library()
            office(root, library, documents)
            pdf(root, documents)
        ordinary()
        REPORT.update(passed=True, ordinary_after=True)
        phase("passed")
        return 0
    except Exception as error:
        try:
            ordinary()
            REPORT["ordinary_after"] = True
        except Exception:
            REPORT["ordinary_after"] = False
        REPORT["exception_type"] = type(error).__name__
        phase(REPORT["phase"])
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
