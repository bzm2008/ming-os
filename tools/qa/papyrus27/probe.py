"""Disposable GUI QA. Only here is a random local UNO pipe enabled. No TCP listener."""
import hashlib
import json
import os
from pathlib import Path
import platform
import signal
import subprocess
import sys
import threading
import time
import uuid

from fixtures import office, pdf
from workbench import documents as files
from workbench.core import Library, WorkbenchError

OUT = Path(sys.argv[1])
ROOT = Path.home()
if os.getuid() == 0 or os.environ.get("MING_PAPYRUS_DISPOSABLE") != "1" or not str(ROOT).startswith("/tmp/papyrus-qa."):
    raise SystemExit("Use the disposable run script.")
limit_file = Path("/sys/fs/cgroup/memory.max")
REPORT = {"passed": False, "arch": platform.machine(), "ram": Path("/proc/meminfo").read_text().splitlines()[0],
          "docker": Path("/.dockerenv").exists(),
          "cgroup_limit_bytes": limit_file.read_text().strip() if limit_file.is_file() else None,
          "engine": "LibreOffice GUI + local UNO test pipe", "cases": {},
          "not_tested": ["physical printer", "Wubi IME", "real Scallion", "all third-party documents",
                         "interactive Okular editing", "physical hardware"]}
LIB = Library()
QUIET = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}


def checkpoint():
    stage = OUT / "pending.json"
    stage.write_text(json.dumps(REPORT, indent=2, ensure_ascii=False) + "\n")
    stage.replace(OUT / "report.json")


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def wait_for(fn, seconds=35):
    stop = time.monotonic() + seconds
    while time.monotonic() < stop:
        value = fn()
        if value:
            return value
        time.sleep(.12)
    diagnostic = subprocess.run(["xwininfo", "-root", "-tree"], stdout=subprocess.PIPE,
                                timeout=4, universal_newlines=True, errors="replace")
    print("Visible test windows on the private X server:", diagnostic.stdout[:3500], flush=True)
    raise RuntimeError("timeout: " + fn.__name__)


def window(pattern):
    result = subprocess.run(["xdotool", "search", "--onlyvisible", "--name", pattern],
                            timeout=4, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True)
    return result.stdout.splitlines()[-1] if result.stdout.strip() else None


def shot(pattern, name):
    wid = wait_for(lambda: window(pattern))
    subprocess.run(["xdotool", "windowactivate", "--sync", wid], check=True, timeout=6)
    time.sleep(.45)
    path = OUT / (name + ".png")
    subprocess.run(["import", "-window", wid, str(path)], check=True, timeout=12)
    from PIL import Image
    with Image.open(path) as image:
        assert image.width > 280 and image.height > 140
    REPORT.setdefault("screenshots", {})[name] = sha(path)


class Engine:
    """Peak observed total resident memory and CPU for this isolated process group."""
    def __init__(self, name):
        self.name = name
        self.stop = threading.Event()
        self.process = None
        self.metrics = {"peak_group_rss_kib": 0, "max_observed_cpu_seconds": 0,
                        "sampling_interval_ms": 200, "rss_includes_shared_pages": True}
        REPORT.setdefault("performance", {})[name] = self.metrics

    def start(self, command):
        self.begin = time.monotonic()
        self.process = subprocess.Popen(command, start_new_session=True)
        self.thread = threading.Thread(target=self.observe, daemon=True)
        self.thread.start()
        return self.process

    def observe(self):
        while not self.stop.wait(.2):
            rss = cpu = 0
            for stat in Path("/proc").glob("[0-9]*/stat"):
                try:
                    fields = stat.read_text().rsplit(")", 1)[1].split()
                    if int(fields[2]) == self.process.pid:
                        rss += int(fields[21]) * os.sysconf("SC_PAGE_SIZE") // 1024
                        cpu += sum(int(x) for x in fields[11:15])
                except (IndexError, OSError, ValueError, UnicodeError):
                    continue
            self.metrics["peak_group_rss_kib"] = max(rss, self.metrics["peak_group_rss_kib"])
            self.metrics["max_observed_cpu_seconds"] = max(round(cpu / os.sysconf("SC_CLK_TCK"), 2),
                                                           self.metrics["max_observed_cpu_seconds"])

    def ready(self):
        self.metrics["first_window_ms"] = round((time.monotonic() - self.begin) * 1000)

    def close(self):
        if self.process is None:
            return
        self.stop.set()
        self.thread.join(2)
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(self.process.pid, sig)
                self.process.wait(timeout=3)
                return
            except ProcessLookupError:
                return
            except subprocess.TimeoutExpired:
                pass


def prop(name, value):
    from com.sun.star.beans import PropertyValue
    p = PropertyValue()
    p.Name, p.Value = name, value
    return p


def load(desktop, path, hidden=False):
    doc = desktop.loadComponentFromURL(path.as_uri(), "_blank", 0, (
        prop("Hidden", hidden), prop("Silent", True), prop("MacroExecutionMode", 0), prop("UpdateDocMode", 0)))
    assert doc and not doc.isReadonly(), path.name
    return doc


def edit(doc, kind, marker):
    if kind in ("docx", "odt"):
        # A table may terminate the imported document. Address the initial
        # editable paragraph explicitly instead of mutating a table boundary.
        cursor = doc.Text.createTextCursor()
        cursor.gotoStart(False)
        cursor.String = marker + " "
    elif kind in ("xlsx", "ods"):
        doc.Sheets.getByIndex(1).getCellRangeByName("B1").String = marker
        doc.calculateAll()
    else:
        doc.DrawPages.getByIndex(1).getByIndex(0).String = marker


def check_doc(doc, kind, marker):
    if kind in ("docx", "odt"):
        assert doc.TextTables.Count == 1 and doc.GraphicObjects.Count == 1
        assert "青岚" in doc.Text.String and marker in doc.Text.String
        assert "杭州" in doc.TextTables.getByIndex(0).getCellByName("A2").String
        return ["text", "Chinese", "table", "image"]
    if kind in ("xlsx", "ods"):
        assert doc.Sheets.Count == 2
        first = doc.Sheets.getByIndex(0)
        assert first.Charts.Count == 1
        cell = first.getCellRangeByName("B5")
        assert cell.Value == 18 and "SUM" in cell.Formula
        assert marker in doc.Sheets.getByIndex(1).getCellRangeByName("B1").String
        return ["sheets", "formula", "value", "chart"]
    assert doc.DrawPages.Count == 2
    slide = doc.DrawPages.getByIndex(1)
    assert any(getattr(slide.getByIndex(i), "String", "") == marker for i in range(slide.Count))
    assert any("GraphicObject" in slide.getByIndex(i).ShapeType for i in range(slide.Count))
    return ["slides", "text object", "picture"]


def office_case():
    import uno
    engine = Engine("office")
    seed = files.acquire(LIB, ROOT / "Paper27.docx")
    pipe = "papyrus" + uuid.uuid4().hex
    profile_arg = "-env:UserInstallation=" + files.profile(LIB).as_uri()
    try:
        def controlled(command):
            assert command[1] == profile_arg and command[-1] == str(seed.file)
            return engine.start(command[:-1] + ["--norestore", "--accept=pipe,name=" + pipe +
                                                 ";urp;StarOffice.ComponentContext", command[-1]])
        files.launch(LIB, seed.file, start=controlled)
        ctx = uno.getComponentContext()
        resolver = ctx.ServiceManager.createInstanceWithContext("com.sun.star.bridge.UnoUrlResolver", ctx)

        def connect():
            try:
                return resolver.resolve("uno:pipe,name=" + pipe + ";urp;StarOffice.ComponentContext")
            except Exception:
                return None

        remote = wait_for(connect, 50)
        desktop = remote.ServiceManager.createInstanceWithContext("com.sun.star.frame.Desktop", remote)

        def initial():
            loaded = desktop.getCurrentComponent()
            return loaded if loaded and getattr(loaded, "URL", "") else None

        first = wait_for(initial)
        assert Path(uno.fileUrlToSystemPath(first.URL)) == seed.file
        wait_for(lambda: window("Paper27"))
        engine.ready()
        # Keep a hidden blank document open between tests so the same engine does not exit.
        blank = desktop.loadComponentFromURL("private:factory/swriter", "_blank", 0, (prop("Hidden", True),))
        cases = [("Paper27", "docx", "odt", "writer8", "writer_pdf_Export"),
                 ("Sheet27", "xlsx", "ods", "calc8", "calc_pdf_Export"),
                 ("Slides27", "pptx", "odp", "impress8", "impress_pdf_Export")]
        for name, original, native, convert, pdf_filter in cases:
            source = ROOT / (name + "." + original)
            digest = sha(source)
            copy = seed if name == "Paper27" else files.acquire(LIB, source)
            doc = first if name == "Paper27" else load(desktop, copy.file)
            for kind in (original, native):
                print("Editing", kind, flush=True)
                marker = "Ming27-" + kind
                started = time.monotonic()
                if kind == native:
                    native_path = ROOT / (name + "." + native)
                    doc.storeAsURL(native_path.as_uri(), (prop("FilterName", convert), prop("Overwrite", False)))
                    doc.close(True)
                    copy = files.acquire(LIB, native_path)
                    doc = load(desktop, copy.file)
                doc.CurrentController.Frame.ContainerWindow.setVisible(True)
                edit(doc, kind, marker)
                shot(name, kind)
                doc.store()
                doc.close(True)
                doc = load(desktop, copy.file)
                verified = check_doc(doc, kind, marker)
                export = ROOT / ("Export-" + kind + ".pdf")
                doc.storeToURL(export.as_uri(), (prop("FilterName", pdf_filter), prop("Overwrite", False)))
                info = files.inspect(export)
                assert info["pages"] and sha(source) == digest
                literal = files.save_as(copy.file, OUT / ("saved." + kind))
                assert sha(literal) == sha(copy.file)
                REPORT["cases"][kind] = {"checked": verified, "saved_sha256": sha(literal),
                                         "exported_pdf_pages": info["pages"], "source_preserved": True,
                                         "edit_capture_reopen_export_ms": round((time.monotonic() - started) * 1000)}
                checkpoint()
            doc.close(True)
        blank.close(True)
    finally:
        engine.close()


def fill_form(copy):
    """Only on this isolated synthetic viewer. Confirm the fixture geometry before sending input."""
    from PIL import Image
    from pypdf import PdfReader
    wid = window("Review27")
    assert wid and subprocess.check_output(["xdotool", "getactivewindow"], universal_newlines=True).strip() == wid
    with Image.open(OUT / "okular.png") as bitmap:
        frame = bitmap.convert("RGB")
    assert frame.size == (910, 512)
    assert frame.getpixel((375, 460)) == (204, 215, 255), "unexpected form location"
    assert min(frame.getpixel((799, 92))) >= 240, "Show Forms not visible"

    def control(*args):
        assert subprocess.check_output(["xdotool", "getactivewindow"], universal_newlines=True).strip() == wid
        subprocess.run(["xdotool", *args], check=True, timeout=4)
        time.sleep(.4)

    control("mousemove", "--window", wid, "828", "98", "click", "1")
    shot("Review27", "form-controls")
    with Image.open(OUT / "form-controls.png") as bitmap:
        enabled = bitmap.convert("RGB")
    # Showing forms may dismiss the notification bar. Locate the upper and
    # lower edges at their rendered position before clicking inside the field.
    # Restrict detection to the field region, excluding the highlighted text at y=315–341.
    rows = [y for y in range(360, 500)
            if sum(min(enabled.getpixel((x, y))) < 240 for x in range(280, 463, 8)) >= 20]
    assert rows and 25 < max(rows) - min(rows) < 60, "form field moved or unavailable"
    midpoint = str((min(rows) + max(rows)) // 2)
    control("mousemove", "--window", wid, "365", midpoint, "click", "1")
    control("key", "--clearmodifiers", "ctrl+a")
    control("type", "--delay", "50", "Suzhou")
    control("key", "Tab")
    control("key", "--clearmodifiers", "ctrl+s")
    shot("Review27", "form-edited")

    def field_saved():
        try:
            with copy.file.open("rb") as stream:
                return PdfReader(stream).get_fields()["city"]["/V"] == "Suzhou"
        except Exception:
            return False

    wait_for(field_saved, 5)
    REPORT["cases"]["okular_form"] = ["Show Forms", "replace Hangzhou with Suzhou", "Ctrl+S", "reopen field value"]
    REPORT["not_tested"].remove("interactive Okular editing")
    REPORT["not_tested"].append("interactive highlight creation")
    checkpoint()


def pdf_case():
    from pypdf import PdfReader
    plain, form = pdf(ROOT)
    digest = sha(form)
    copy = files.acquire(LIB, form)
    reader = PdfReader(copy.file)
    assert reader.get_fields()["city"]["/V"] == "Hangzhou"
    assert {"/Text", "/Highlight", "/Widget"} <= {ref.get_object()["/Subtype"] for ref in reader.pages[0]["/Annots"]}
    reader.stream.close()
    result = files.annotate(copy.file, OUT / "reviewed.pdf", 1, "青岚审阅", files.version(copy.file))
    after = PdfReader(result)
    assert after.get_fields()["city"]["/V"] == "Hangzhou"
    assert after.pages[0]["/Annots"][-1].get_object()["/Contents"] == "青岚审阅"
    assert any(a.get_object()["/Subtype"] == "/Highlight" for a in after.pages[0]["/Annots"])
    assert result.read_bytes().startswith(form.read_bytes())
    after.stream.close()
    engine = Engine("okular")
    try:
        files.launch(LIB, copy.file, start=engine.start)
        wait_for(lambda: window("Review27"))
        engine.ready()
        shot("Review27", "okular")
        try:
            fill_form(copy)
        except Exception:
            import traceback
            traceback.print_exc()
            REPORT["cases"]["okular_form"] = {"confirmed": False}
    finally:
        engine.close()
    try:
        files.pdf_task(copy.file, OUT / "forbidden.pdf", pages="1")
    except WorkbenchError as error:
        assert "表单" in str(error) and not (OUT / "forbidden.pdf").exists()
    else:
        raise AssertionError("form split not blocked")
    extracted = files.pdf_task(plain, OUT / "extracted.pdf", pages="2")
    merged = files.pdf_task(plain, OUT / "merged.pdf", append=extracted)
    text = files.pdf_task(plain, OUT / "ocr.txt", ocr=True, pages="1")
    assert "MING" in text.read_text().upper()
    assert files.inspect(merged)["pages"] == 3 and sha(form) == digest
    assert "Review page 2" in PdfReader(merged).pages[2].extract_text()
    assert sha(form) == digest
    REPORT["cases"]["pdf"] = ["Okular window", "read highlight and form", "write and reopen incremental note", "protected form split",
                              "page extraction", "append and verify page order", "offline OCR English token"]
    checkpoint()


def desk_case():
    engine = Engine("papyrus")
    try:
        engine.start([sys.executable, "-P", "-m", "workbench", "ui"])
        wait_for(lambda: window("Papyrus.*文档工作台"))
        engine.ready()
        shot("Papyrus.*文档工作台", "home")
        # GApplication forwards this request to the already running workbench.
        original = ROOT / "Pages27.pdf"
        if not original.exists():
            pdf(ROOT)
        before = sha(original)
        subprocess.run([sys.executable, "-P", "-m", "workbench", "ui", "--open", str(original)],
                       check=True, timeout=12)
        wait_for(lambda: window("Pages27"))
        shot("Papyrus.*本地办公文件", "file-desk")
        entry = next(d for d in files.recent(LIB) if "Pages27" in d.file.name)
        assert sha(entry.file) == sha(entry.original) == sha(original) == before
    finally:
        engine.close()
    REPORT["cases"]["papyrus"] = ["workbench UI", "GApplication open", "Okular handoff", "byte exact backup"]
    checkpoint()


if __name__ == "__main__":
    checkpoint()
    wm = subprocess.Popen(["openbox"], **QUIET)
    failed = []
    try:
        time.sleep(.7)
        office(ROOT)
        for operation in (office_case, pdf_case, desk_case):
            try:
                operation()
            except Exception:
                import traceback
                traceback.print_exc()
                failed.append(operation.__name__)
                checkpoint()
        peak = Path("/sys/fs/cgroup/memory.peak")
        if peak.is_file() and REPORT["docker"]:
            REPORT["container_peak_bytes"] = peak.read_text().strip()
        if REPORT["cases"].get("okular_form") == {"confirmed": False}:
            failed.append("okular_form")
        REPORT["failed"] = failed
        REPORT["passed"] = not failed
        checkpoint()
    finally:
        wm.terminate()
        wm.wait(timeout=4)
    if failed:
        raise SystemExit(1)
