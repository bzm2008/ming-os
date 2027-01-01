"""Observe only the real installed Dock in the offline 2 GiB desktop QA guest.

Run serially after OOBE in the owner's X11 session with
/usr/bin/python3 -IB installed.py <full-source-commit> <new-output-directory>
No settings edits, synthetic windows, clicks, keystrokes or full-screen capture.
"""
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import sys
from time import monotonic, sleep


def check(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def guard(sha, out):
    check(sys.platform == "linux" and sys.flags.isolated and os.getuid() == os.geteuid() == 1000
          and pwd.getpwuid(1000).pw_name == "ming" and Path.home() == Path("/home/ming")
          and re.fullmatch(r":[0-9]+(?:\.0)?", os.environ.get("DISPLAY", "")), "private session only")
    dmi = Path("/sys/class/dmi/id")
    for key, value in (("sys_vendor", "QEMU"), ("product_name", "Ming2702QA"), ("product_version", "desktop")):
        check((dmi / key).read_text().strip() == value, "wrong VM")
    check(not Path("/run/live/medium").is_mount() and "boot=live" not in Path("/proc/cmdline").read_text()
          and Path("/etc/ming-ota-slot").read_text().strip() == "A", "not installed A")
    build = json.loads(Path("/etc/ming-os-build.json").read_bytes())
    check(re.fullmatch("[a-f0-9]{40}", sha) and build["source_commit"] == sha
          and build["architecture"] == "amd64", "wrong build")
    memory = int(re.search(r"^MemTotal:\s+(\d+) kB", Path("/proc/meminfo").read_text(), re.M)[1])
    check(1700 * 1024 <= memory <= 2048 * 1024, "expected 2 GiB")
    check(out.is_absolute() and out.parent.resolve(strict=True) == out.parent, "unsafe output directory")
    out.mkdir(mode=0o700, exist_ok=False)
    return memory


def terminals(frame):
    # Scan the title strip of the actual app-terminal.svg, #547286. Require
    # its dark, blue-shaded body directly below. Never assume a pinned index.
    result = []
    line = frame.crop((0, 18, frame.width, 19))
    pixels = "".join("1" if abs(r - 84) <= 3 and abs(g - 114) <= 3 and abs(b - 134) <= 3
                     else "0" for r, g, b in line.getdata())
    for match in re.finditer(r"1{22,36}", pixels):
        cx = (match.start() + match.end()) // 2
        if 25 <= cx < frame.width - 25:
            r, g, b = frame.getpixel((cx + 4, 26))
            if 27 <= r <= 52 and 50 <= g <= 80 and 70 <= b <= 102 and 14 <= b - g <= 24:
                result.append(cx)
    return result


def span(tile):
    from PIL import ImageChops
    _, green, blue = tile.crop((0, 0, 50, 51)).split()
    # B-G isolates the blue terminal from the green-tinted glass and marker.
    blue_ink = ImageChops.subtract(blue, green).point(lambda v: 255 if 14 <= v <= 25 else 0)
    bbox = ImageChops.darker(blue_ink, green.point(lambda g: 255 if g < 128 else 0)).getbbox()
    check(bbox and bbox[1] > 0 and 0 < bbox[0] < bbox[2] < 50, "missing or clipped terminal")
    return bbox[2] - bbox[0]


def probe(out, report):
    from PIL import Image
    from Xlib import X, error
    from Xlib.display import Display
    from Xlib.ext import xtest

    bus = Display()
    root = bus.screen().root
    geo = root.get_geometry()
    check((geo.width, geo.height, geo.depth) == (1280, 800, 24), "unexpected screen")
    title = bus.intern_atom("_NET_WM_NAME")
    matches = []
    for win in root.query_tree().children:
        try:
            value = win.get_full_property(title, X.AnyPropertyType)
            if value and bytes(value.value) == b"Ming dock" and win.get_attributes().map_state == X.IsViewable:
                matches.append(win)
        except error.BadWindow:
            continue
    check(len(matches) == 1, "expected a single visible Dock")
    dock = matches[0]
    pid = dock.get_full_property(bus.intern_atom("_NET_WM_PID"), X.AnyPropertyType).value[0]
    args = Path("/proc", str(pid), "cmdline").read_bytes().split(b"\0")
    check(b"/usr/bin/ming-shell" in args[:4], "wrong Dock owner")

    def geometry():
        rect = dock.get_geometry()
        return rect.x, rect.y, rect.width, rect.height

    def capture(rect):
        data = root.get_image(*rect, X.ZPixmap, 0xffffff)
        return Image.frombytes("RGB", rect[2:], data.data, "raw", "BGRX")

    def move(point):
        xtest.fake_input(bus, X.MotionNotify, x=point[0], y=point[1])
        bus.sync()

    initial = root.query_pointer()
    check(not initial.mask & (X.Button1Mask | X.Button2Mask | X.Button3Mask), "pointer already busy")
    rect = geometry()
    x, y, width, height = rect
    check(160 < x and x + width < 1030 and 240 <= width <= 850 and (y, height) == (724, 60),
          "requires default split layout")
    report.update(surface=rect, shell_pid=pid, screen=[1280, 800], trials=[])
    safe = (640, 650)
    try:
        move(safe)
        sleep(.45)
        rest = capture(rect)
        rest.save(out / "rest.png")
        centers = terminals(rest)
        check(len(centers) == 1, "terminal icon ambiguous or absent")
        cx, = centers
        tile = (x + cx - 25, y, 50, height)
        base = span(capture(tile))
        check(33 <= base <= 36, "unexpected resting icon")
        report.update(terminal_center=[x + cx, y + 30], rest_px=base)
        # Save raw samples before PNG encoding. Retry only a missed intermediate
        # frame, never a failed geometry, restoration or peak-width check.
        for trial in range(3):
            frames = []
            begin = monotonic()
            move(report["terminal_center"])
            while monotonic() - begin < .28:
                frame = capture(tile)
                frames.append((round((monotonic() - begin) * 1000, 2), frame))
                sleep(.007)
            hovered = capture(rect)
            stable = geometry() == rect
            move(safe)
            sleep(.38)
            restored = capture(rect)
            hovered.save(out / "hover.png")
            restored.save(out / "returned.png")
            check(stable and geometry() == rect, "Dock moved")
            cut = (cx - 25, 0, cx + 25, height)
            peak, returned = span(hovered.crop(cut)), span(restored.crop(cut))
            readings = [(ms, span(image)) for ms, image in frames]
            report["trials"].append(dict(hover_px=peak, returned_px=returned, ms_px=readings))
            check(1.14 <= peak / base <= 1.28 and returned == base, "unexpected 2 GiB zoom or return")
            middle = [i for i, (_, size) in enumerate(readings) if base < size < peak]
            if middle:
                index = middle[len(middle) // 2]
                frames[index][1].save(out / "transition.png")
                report.update(intermediate_ms=readings[index][0], intermediate_px=readings[index][1],
                              stationary_surface=True, hover_px=peak, returned_px=returned)
                return
        raise RuntimeError("no intermediate frame captured")
    finally:
        move((initial.root_x, initial.root_y))
        bus.close()


def main(sha, out):
    memory = guard(sha, out)
    report = dict(accepted=False, installed_vm=True, memory_kib=memory, source_commit=sha,
                  mode="split", clicks=False, settings_changed=False)
    try:
        probe(out, report)
        report["accepted"] = True
    finally:
        report["files"] = {f.name: hashlib.sha256(f.read_bytes()).hexdigest()
                           for f in out.glob("*.png") if f.is_file() and not f.is_symlink()}
        (out / "result.json").write_text(json.dumps(report, indent=2))


if __name__ == "__main__":
    main(sys.argv[1], Path(sys.argv[2]))
