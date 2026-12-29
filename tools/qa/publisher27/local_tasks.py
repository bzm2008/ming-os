"""Only synthetic offline desktop workloads. No in-app consent, sign-in or networking."""
import base64
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import time
import tempfile

from PIL import Image, ImageChops, ImageStat
from pilot import command, event

GRAPHS = "se.sjoerd.Graphs"
COMPARE = "io.github.gimletlove.imagecompare"
SWITCH = "io.gitlab.adhami3310.Converter"
SCRATCH = "org.scratchmark.Scratchmark"
COLLISION = "dev.geopjr.Collision"
WILDCARD = "net.ffkkinos.Wildcard"
CONTRAST = "org.gnome.design.Contrast"
CURTAIL = "com.github.huluti.Curtail"
QUICK = "io.github.mihnea_radulescu.quickpdfjoin"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def wait_for(predicate, name, timeout=16):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        try:
            value = predicate()
            if value:
                return value
        except (subprocess.CalledProcessError, FileNotFoundError):
            pass
        time.sleep(0.2)
    raise TimeoutError(name)


def launch(app, files, find_window, stderr=subprocess.DEVNULL):
    args = ["flatpak", "run", "--user"]
    if app in (GRAPHS, COMPARE, SWITCH, COLLISION):
        args += ["--file-forwarding", app, "@@", *(str(f) for f in files), "@@"]
    elif app == CURTAIL:
        # The package requests home access. Only the newly created test
        # directory contains the image and the expected safe-mode sibling.
        args += [app, *(str(f) for f in files)]
    else:
        raise ValueError("unknown workload")
    proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=stderr)
    wait_for(lambda: find_window(app), "application window")
    time.sleep(2)
    require(proc.poll() is None and wait_for(lambda: find_window(app), "stable window", 5), "program exited")
    return proc


def _active_once():
    window = command("xdotool", "getactivewindow")
    title = command("xdotool", "getwindowname", window)
    wm = command("xprop", "-id", window, "WM_CLASS").lower()
    return window, title, wm


def active():
    return wait_for(_active_once, "active window title", 4)


def graph_key(key):
    _window, title, wm = active()
    require("graphs" in wm and not any(phrase in title.lower() for phrase in
                                        ("login", "license", "agreement", "user consent", "permission", "welcome")),
            "not the reviewed Graphs window")
    command("xdotool", "key", "--clearmodifiers", key)
    time.sleep(1.0)


def save_file(path):
    def dialog():
        window, title, wm = active()
        if ("portal" in wm or "graphs" in wm) and title.lower() in (
                "save", "save file", "save a file", "save as", "export", "export figure", "save project", "select a file"):
            return window
    try:
        wanted = wait_for(dialog, "file dialog", 8)
    except TimeoutError:
        raise ValueError("No reviewed save dialog: " + str(active())[0:140])
    require(path.is_absolute() and not path.exists() and path.parent == Path.home() / "ming-graphs",
            "output must be a new synthetic file")
    command("xdotool", "key", "--clearmodifiers", "ctrl+a")
    command("xdotool", "type", "--delay", "12", "--clearmodifiers", str(path))
    require(dialog() == wanted, "save target changed")
    command("xdotool", "key", "Return")
    wait_for(lambda: path.is_file() and path.stat().st_size > 100, "save " + path.name)
    time.sleep(1)


def graphs(find_window, capture, close):
    with tempfile.TemporaryFile() as trace:
        try:
            _graph_task(find_window, capture, close, trace)
        except Exception:
            trace.seek(0)
            messages = trace.read(24576).decode("utf-8", "replace").splitlines()
            event("task_step", app_id=GRAPHS, step="private fixture diagnostics",
                  log=[line[:180] for line in messages[-10:]])
            raise


def _graph_task(find_window, capture, close, trace):
    root = Path.home() / "ming-graphs"
    root.mkdir(mode=0o700)
    paths = [root / "linear.txt", root / "quadratic.txt"]
    xs, ys = list(range(6)), [[2*i+1 for i in range(6)], [i*i for i in range(6)]]
    for path, seq in zip(paths, ys):
        path.write_text("".join(f"{x} {y}\n" for x, y in zip(xs, seq)))
    initial = [digest(path) for path in paths]
    process = launch(GRAPHS, paths, find_window, trace)
    event("task_step", app_id=GRAPHS, step="import parameters")
    # Upstream v2.0.10 focuses the Import button for tabular data.
    graph_key("Return")
    time.sleep(1)
    project = root / "two-series.graphs"
    image_path = root / "two-series.png"
    graph_key("ctrl+s")
    save_file(project)
    data = json.loads(project.read_text())
    values = [item["data"][:2] for item in data["data"]]
    require(len(values) == 2 and all([xs, seq] in values for seq in ys), "project series mismatch")
    event("task_step", app_id=GRAPHS, step="saved two editable series", sha256=digest(project))
    require([digest(p) for p in paths] == initial, "changed input")
    saved = digest(project)
    time.sleep(1.5)
    event("task_step", app_id=GRAPHS, step="post-save process", status=process.poll(), series=values)
    if process.poll() is None:
        window, _, _ = wait_for(lambda: find_window(GRAPHS), "after project save", 6)
        close(GRAPHS, window)
    first_status = process.wait(8)
    event("task_step", app_id=GRAPHS, step="reopen requested", prior_exit=first_status)
    process = launch(GRAPHS, [project], find_window, trace)
    window, _, geo = wait_for(lambda: find_window(GRAPHS), "reopened chart")
    wait_for(lambda: "two-series" in active()[1].lower(), "saved project not reopened", 8)
    proof = capture(geo, True)
    event("task_step", app_id=GRAPHS, step="reopened saved project", sha256=digest(project),
          image_sha256=proof["image_sha256"])
    graph_key("ctrl+e")
    event("task_step", app_id=GRAPHS, step="export settings", status=process.poll())
    graph_key("Return")
    save_file(image_path)
    with Image.open(image_path) as chart:
        require(chart.format == "PNG" and min(chart.size) >= 128, "empty export")
        dims = chart.size
        colors = chart.convert("RGBA").getdata()
        colorful = sum(1 for r, g, b, a in colors if a > 160 and max(r, g, b) - min(r, g, b) > 50)
        require(colorful > 100, "no colored curves")
    event("task_step", app_id=GRAPHS, step="PNG readback", png_sha256=digest(image_path),
          dimensions=dims, color_pixels=colorful)
    window, _, _ = wait_for(lambda: find_window(GRAPHS), "after export")
    close(GRAPHS, window)
    require(process.wait(8) == 0 and first_status == 0 and digest(project) == saved
            and [digest(p) for p in paths] == initial, "exit status or source/project changed")
    event("task_result", app_id=GRAPHS, input_sha256=initial, project_sha256=saved, series=values,
          png_sha256=digest(image_path), png_dimensions=dims, color_pixels=colorful, reopen=True, **proof)


def curtail(find_window, capture, close):
    root = Path.home() / "ming-curtail"
    root.mkdir(mode=0o700)
    source = root / "fixture.png"
    output = root / "fixture-min.png"
    image = Image.new("RGB", (640, 360), (57, 118, 182))
    image.paste((244, 215, 128), (120, 50, 530, 270))
    image.save(source, compress_level=0)
    original = digest(source)
    process = launch(CURTAIL, [source], find_window)
    wait_for(lambda: output.is_file() and output.stat().st_size > 100, "safe-mode compressed sibling")
    time.sleep(1)
    with Image.open(output) as compressed:
        require(compressed.format == "PNG" and compressed.size == image.size, "wrong format or dimensions")
        error = max(ImageStat.Stat(ImageChops.difference(image, compressed.convert("RGB"))).mean)
        require(error < 1.0 and output.stat().st_size < source.stat().st_size, "unexpected compression result")
    window, _, geo = find_window(CURTAIL)
    proof = capture(geo, True)
    close(CURTAIL, window)
    require(process.wait(8) == 0 and digest(source) == original, "source modified or abnormal exit")
    event("task_result", app_id=CURTAIL, source_sha256=original, output_sha256=digest(output),
          dimensions=image.size, maximum_channel_mae=error, original_bytes=source.stat().st_size,
          output_bytes=output.stat().st_size, **proof)


def quick_pdf(find_window, capture, close):
    from reportlab.pdfgen.canvas import Canvas

    root = Path.home() / "ming-pdf"
    root.mkdir(mode=0o700)
    inputs = [root / f"input-{page}.pdf" for page in (1, 2)]
    texts = ["Alpha 147", "Beta 258"]
    for path, text in zip(inputs, texts):
        pdf = Canvas(str(path), pagesize=(480, 300))
        pdf.drawString(50, 200, text)
        pdf.showPage()
        pdf.save()
    originals = [digest(path) for path in inputs]
    output = root / "joined.pdf"
    process = subprocess.Popen(["flatpak", "run", "--user", QUICK], stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    wait_for(lambda: find_window(QUICK), "Quick PDF Join")
    time.sleep(1)

    def action(fraction):
        window, _, (x, y, width, height) = find_window(QUICK)
        active_id, _, wm = active()
        require("quickpdfjoin" in wm and int(window, 16) == int(active_id)
                and (width, height) == (800, 450), "unexpected Quick PDF Join layout")
        command("xdotool", "mousemove", str(x + width // 2), str(y + round(height * fraction)), "click", "1")
        time.sleep(0.7)

    def choose(path, save=False):
        # Only select the synthetic files in the recognized GTK file portal.
        def portal():
            window, title, wm = active()
            verbs = ("save", "join", "output", "export") if save else ("open", "select", "add", "choose")
            if "portal" in wm and any(word in title.lower() for word in verbs):
                return window
        try:
            target = wait_for(portal, "GTK chooser", 6)
        except TimeoutError:
            raise ValueError("unrecognized file chooser " + str(active())[:150])
        require(path.parent == root and path.exists() != save, "unexpected input or output")
        command("xdotool", "key", "--clearmodifiers", "ctrl+a" if save else "ctrl+l")
        time.sleep(0.3)
        command("xdotool", "type", "--clearmodifiers", "--delay", "14", str(path))
        time.sleep(0.5)
        require(target == portal(), "chooser changed")
        command("xdotool", "key", "Return")
        time.sleep(1.4)

    for path in inputs:
        action(0.73)
        choose(path)
    window, _, geometry = find_window(QUICK)
    proof = capture(geometry, True)
    action(0.90)
    choose(output, save=True)
    wait_for(lambda: output.is_file() and output.stat().st_size > 100, "joined PDF")
    time.sleep(0.8)
    readback = command("pdftotext", str(output), "-").split("\f")
    require([page.strip() for page in readback if page.strip()] == texts, "joined document order")
    info = command("pdfinfo", str(output)).splitlines()
    require(any(row.split() == ["Pages:", "2"] for row in info), "joined document page count")
    require([digest(path) for path in inputs] == originals, "source changed")
    event("task_step", app_id=QUICK, step="merged PDF readback", pages=2, order=texts,
          originals=originals, output_sha256=digest(output))
    # Avalonia publishes the result document before mapping its modal dialog.
    # Inspect that precise modal, even when the parent still owns X11 focus.
    def success_dialog():
        ids = command("xdotool", "search", "--onlyvisible", "--name", "^Output PDF File Successfully Saved$").splitlines()
        if len(ids) == 1:
            handle = ids[0]
            wm_class = command("xprop", "-id", handle, "WM_CLASS").lower()
            title = command("xdotool", "getwindowname", handle)
            if "quickpdfjoin" in wm_class and title.lower() == "output pdf file successfully saved":
                return handle
    dialog = wait_for(success_dialog, "success modal", 10)
    geometry = command("xdotool", "getwindowgeometry", "--shell", dialog)
    info = dict(row.split("=", 1) for row in geometry.splitlines() if "=" in row)
    w, h = [int(info[k]) for k in ("WIDTH", "HEIGHT")]
    require(350 < w < 600 and 90 < h < 220 and success_dialog() == dialog, "unexpected success window")
    event("task_step", app_id=QUICK, step="success notification", geometry=[w, h])
    command("xdotool", "mousemove", "--window", dialog, str(round(0.87*w)), str(round(0.75*h)))
    time.sleep(0.25)
    require(success_dialog() == dialog, "modal changed")
    command("xdotool", "click", "1")
    wait_for(lambda: int(active()[0]) == int(window, 16), "return to PDF list", 6)
    time.sleep(0.4)
    close(QUICK, window)
    require(process.wait(8) == 0 and [digest(path) for path in inputs] == originals, "inputs or exit")
    event("task_result", app_id=QUICK, pages=2, order=texts, input_sha256=originals,
          output_sha256=digest(output), **proof)


def clipboard():
    result = subprocess.run(["xclip", "-selection", "clipboard", "-o"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=2)
    return result.stdout[:4096].decode("utf-8", "replace").strip() if result.returncode == 0 else ""


def press_if_active(window, key):
    # Only local, synthetic test data is on this X display.
    check_id, title, _ = active()
    require(int(check_id) == int(window, 16) and not any(
        s in title.lower() for s in ("sign in", "log in", "license", "privacy", "agreement")), "unexpected focus")
    command("xdotool", "key", "--clearmodifiers", key)
    time.sleep(0.12)


def scratchmark(find_window, capture, close):
    library = Path.home() / ".var/app" / SCRATCH / "data" / SCRATCH / "library"
    require(library.is_dir(), "missing built-in library")
    source = library / "MingDraft.md"
    require(not source.exists(), "duplicate scratch file")
    process = subprocess.Popen(["flatpak", "run", "--user", SCRATCH], stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    window, _, geo = wait_for(lambda: find_window(SCRATCH), "writing window")
    time.sleep(1)
    press_if_active(window, "ctrl+n")
    time.sleep(0.6)
    press_if_active(window, "ctrl+a")
    command("xdotool", "type", "--delay", "35", "MingDraft")
    press_if_active(window, "ctrl+a")
    press_if_active(window, "ctrl+c")
    require(clipboard() == "MingDraft", "not the new document entry")
    press_if_active(window, "Return")
    wait_for(source.is_file, "new library document", 6)
    time.sleep(0.8)
    press_if_active(window, "ctrl+End")
    text = "Test fixture 927"
    command("xdotool", "type", "--delay", "30", text)
    press_if_active(window, "ctrl+s")
    wait_for(lambda: text in source.read_text(), "plain Markdown readback", 6)
    proof = capture(geo, True)
    saved = digest(source)
    close(SCRATCH, window)
    require(process.wait(8) == 0 and source.is_file() and digest(source) == saved, "saved text changed on exit")
    event("task_result", app_id=SCRATCH, workload="library new note, save and file readback", sha256=saved, **proof)


def image_import(app_id, find_window, capture, close):
    root = Path.home() / ("ming-" + app_id)
    root.mkdir(mode=0o700)
    colors = [(17, 202, 91), (220, 77, 148)]
    first = root / "first.png"
    image = Image.new("RGB", (320, 240), colors[0])
    if app_id == SWITCH:
        image.paste(colors[1], (160, 0, 320, 240))
    image.save(first)
    files = [first]
    if app_id == COMPARE:
        second = root / "second.png"
        Image.new("RGB", image.size, colors[1]).save(second)
        files.append(second)
    original = [digest(file) for file in files]
    process = launch(app_id, files, find_window)
    window, _, geo = find_window(app_id)
    proof = capture(geo, True)
    with Image.open(BytesIO(base64.b64decode(proof["preview"]))) as image:
        pixels = list(image.convert("RGB").getdata())
        counts = [sum(all(abs(p-c) <= 5 for p, c in zip(pixel, color)) for pixel in pixels) for color in colors]
    require(min(counts) >= 100, "both expected source colors not visible")
    close(app_id, window)
    require(process.wait(8) == 0 and [digest(file) for file in files] == original, "input or exit")
    event("task_result", app_id=app_id, workload="local image import and visible colors only", sources=original,
          preview_color_counts=counts, conversion_tested=False, **proof)


def collision(find_window, capture, close):
    source = Path.home() / "ming-checksum-example.txt"
    with source.open("xb") as stream:
        stream.write(b"Local test document for Ming OS\n")
    expected = digest(source)
    process = launch(COLLISION, [source], find_window)
    window, _, geo = find_window(COLLISION)
    # The verified 3.14.1 UI places the SHA256 copy button in row 3.
    x, y, w, h = geo
    require((w, h) == (600, 460) and int(active()[0]) == int(window, 16), "unrecognized digest window")
    command("xdotool", "mousemove", str(x + round(w * .81)), str(y + round(h * .42)), "click", "1")
    wait_for(lambda: "".join(clipboard().lower().split()) == expected, "SHA256 copy readback", 4)
    proof = capture(geo, True)
    close(COLLISION, window)
    require(process.wait(8) == 0 and digest(source) == expected, "input or exit")
    event("task_result", app_id=COLLISION, workload="SHA256 displayed and copied", verified_hash=expected, **proof)


def visual_tool(app_id, find_window, capture, close):
    process = subprocess.Popen(["flatpak", "run", "--user", app_id], stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    window, _, geo = wait_for(lambda: find_window(app_id), "utility window")
    time.sleep(1.2)

    def raster():
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "sample.png"
            command("scrot", "-a", ",".join(map(str, geo)), str(path))
            with Image.open(path) as image:
                return image.convert("RGB")

    if app_id == CONTRAST:
        def dominant(image):
            colors = image.getcolors(image.width * image.height)
            count, color = max((n, color) for n, color in colors if max(color)-min(color) >= 20)
            require(count > image.width * image.height * .07, "no dominant color area")
            return color
        original = dominant(raster())
        press_if_active(window, "ctrl+r")
        time.sleep(0.6)
        changed = dominant(raster())
        require(max(abs(a-b) for a, b in zip(original, changed)) > 40, "foreground/background swap")
        proof = capture(geo, True)
        press_if_active(window, "ctrl+r")
        time.sleep(0.6)
        require(dominant(raster()) == original, "color restoration")
        result = dict(workload="reverse foreground/background colors twice", original=original, swapped=changed)
    elif app_id == WILDCARD:
        x, y, width, height = geo
        regex = "[0-9]+"
        text = "alpha 147 beta 258"
        press_if_active(window, "ctrl+a")
        command("xdotool", "type", "--clearmodifiers", "--delay", "24", regex)
        press_if_active(window, "ctrl+a")
        press_if_active(window, "ctrl+c")
        require(clipboard() == regex, "regex entry")
        command("xdotool", "mousemove", str(x+width//4), str(y+height//3), "click", "1")
        press_if_active(window, "ctrl+a")
        command("xdotool", "type", "--clearmodifiers", "--delay", "24", text)
        time.sleep(0.7)
        image = raster()
        counts = [dict((color, n) for n, color in image.getcolors(image.width*image.height)).get(target, 0)
                  for target in ((153, 193, 241), (98, 160, 234))]
        require(min(counts) > 25, "two expected match colors not found")
        proof = capture(geo, True)
        result = dict(workload="regex input and alternating highlights", expression=regex,
                      input=text, match_color_pixels=counts)
    else:
        raise ValueError("unreviewed app")
    close(app_id, window)
    require(process.wait(8) == 0, "exit")
    event("task_result", app_id=app_id, **result, **proof)


def exercise(app_id, find_window, capture, close):
    require(os.getuid() == 1000 and os.uname().nodename == "publisher-lab"
            and Path.cwd() == Path("/lab") and Path.home() == Path("/home/testuser")
            and os.listdir("/sys/class/net") == ["lo"], "restricted fixture only")
    if app_id in (CONTRAST, WILDCARD):
        return visual_tool(app_id, find_window, capture, close)
    if app_id in (COMPARE, SWITCH):
        return image_import(app_id, find_window, capture, close)
    task = {GRAPHS: graphs, CURTAIL: curtail, QUICK: quick_pdf,
            SCRATCH: scratchmark, COLLISION: collision}.get(app_id)
    if task:
        task(find_window, capture, close)
