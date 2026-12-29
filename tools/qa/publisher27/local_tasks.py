"""Only synthetic offline desktop workloads. No in-app consent, sign-in or networking."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time

from PIL import Image, ImageChops, ImageStat
from pilot import command, event

GRAPHS = "se.sjoerd.Graphs"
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


def launch(app, files, find_window):
    args = ["flatpak", "run", "--user"]
    if app == GRAPHS:
        args += ["--file-forwarding", app, "@@", *(str(f) for f in files), "@@"]
    elif app == CURTAIL:
        # The package requests home access. Only the newly created test
        # directory contains the image and the expected safe-mode sibling.
        args += [app, *(str(f) for f in files)]
    else:
        raise ValueError("unknown workload")
    proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    wait_for(lambda: find_window(app), "application window")
    time.sleep(2)
    require(proc.poll() is None and find_window(app), "program exited")
    return proc


def active():
    window = command("xdotool", "getactivewindow")
    title = command("xdotool", "getwindowname", window)
    wm = command("xprop", "-id", window, "WM_CLASS").lower()
    return window, title, wm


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
    root = Path.home() / "ming-graphs"
    root.mkdir(mode=0o700)
    paths = [root / "linear.txt", root / "quadratic.txt"]
    xs, ys = list(range(6)), [[2*i+1 for i in range(6)], [i*i for i in range(6)]]
    for path, seq in zip(paths, ys):
        path.write_text("".join(f"{x} {y}\n" for x, y in zip(xs, seq)))
    initial = [digest(path) for path in paths]
    process = launch(GRAPHS, paths, find_window)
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
    graph_key("ctrl+e")
    graph_key("Return")
    save_file(image_path)
    with Image.open(image_path) as chart:
        require(chart.format == "PNG" and min(chart.size) >= 128, "empty export")
        dims = chart.size
        colors = chart.convert("RGBA").getdata()
        colorful = sum(1 for r, g, b, a in colors if a > 160 and max(r, g, b) - min(r, g, b) > 50)
        require(colorful > 100, "no colored curves")
    window, _, _ = find_window(GRAPHS)
    close(GRAPHS, window)
    require(process.wait(8) == 0, "exit after save")
    saved = digest(project)
    process = launch(GRAPHS, [project], find_window)
    window, _, geo = find_window(GRAPHS)
    require("two-series" in active()[1].lower(), "saved project not reopened")
    proof = capture(geo, True)
    close(GRAPHS, window)
    require(process.wait(8) == 0 and digest(project) == saved and [digest(p) for p in paths] == initial,
            "source or project changed")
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
    if "quickpdfjoin" in active()[2]:
        command("xdotool", "key", "Escape")
        time.sleep(0.3)
    close(QUICK, window)
    require(process.wait(8) == 0 and [digest(path) for path in inputs] == originals, "inputs or exit")
    event("task_result", app_id=QUICK, pages=2, order=texts, input_sha256=originals,
          output_sha256=digest(output), **proof)


def exercise(app_id, find_window, capture, close):
    require(os.getuid() == 1000 and os.uname().nodename == "publisher-lab"
            and Path.cwd() == Path("/lab") and Path.home() == Path("/home/testuser")
            and os.listdir("/sys/class/net") == ["lo"], "restricted fixture only")
    task = {GRAPHS: graphs, CURTAIL: curtail, QUICK: quick_pdf}.get(app_id)
    if task:
        task(find_window, capture, close)
