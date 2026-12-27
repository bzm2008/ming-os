"""Load production Xcursor files and independently read back the X server sprite."""
from array import array
import ctypes as c
from pathlib import Path
import subprocess

from PIL import Image


def exercise(output):
    probe = Path.home() / "cursor-readback"
    subprocess.run(["cc", "-std=c11", "-Wall", "-Wextra", "-Werror",
                    str(Path(__file__).with_name("cursor-readback.c")),
                    "-lxcb-xfixes", "-lxcb", "-o", str(probe)], check=True, timeout=8)

    def readback():
        raw = array("I", subprocess.check_output([str(probe)], timeout=3))
        width, height, xhot, yhot = raw[:4]
        assert len(raw) == 4 + width * height
        return (width, height, xhot, yhot), raw[4:]

    x = c.CDLL("libX11.so.6")
    lib = c.CDLL("libXcursor.so.1")
    x.XOpenDisplay.restype = c.c_void_p
    x.XDefaultRootWindow.restype = c.c_ulong
    lib.XcursorLibraryLoadCursor.argtypes = [c.c_void_p, c.c_char_p]
    lib.XcursorLibraryLoadCursor.restype = c.c_ulong
    d = c.c_void_p(x.XOpenDisplay(None))
    assert d
    root = c.c_ulong(x.XDefaultRootWindow(d))
    shapes = {"left_ptr": (3, 2), "text": (12, 12), "pointer": (8, 3), "watch": (12, 12),
              "progress": (3, 2), "ew-resize": (12, 12), "ns-resize": (12, 12),
              "nwse-resize": (12, 12), "nesw-resize": (12, 12), "move": (12, 12)}
    results = []
    try:
        x.XWarpPointer(d, 0, root, 0, 0, 0, 0, 48, 48)
        x.XSync(d, 0)
        for theme, size in (("MingJade", 48), ("Adwaita", 24), ("MingJade", 24)):
            subprocess.run(["assets/ming-cursors27/apply-session", theme, str(size)], check=True, timeout=5)
            lines = subprocess.check_output(["xrdb", "-query"], universal_newlines=True, timeout=3)
            resources = dict(line.split(":", 1) for line in lines.splitlines() if ":" in line)
            assert resources["Xcursor.theme"].strip() == theme
            assert resources["Xcursor.size"].strip() == str(size)
            actual, pixels = readback()
            print("X11 root", theme, size, actual, flush=True)
            if theme == "MingJade":
                assert actual == (size, size, size // 8, size // 12), actual
            assert any(pixel & 0xffffff == 0x102c2a for pixel in pixels) == (theme == "MingJade")

        assert lib.XcursorSetTheme(d, c.c_char_p(b"MingJade"))
        for size in [24, 48, 96]:
            assert lib.XcursorSetDefaultSize(d, c.c_int(size))
            for name, point in shapes.items():
                cursor = c.c_ulong(lib.XcursorLibraryLoadCursor(d, name.encode()))
                assert cursor.value, name
                x.XDefineCursor(d, root, cursor)
                x.XSync(d, 0)
                actual, pixels = readback()
                x.XFreeCursor(d, cursor)
                expected = (size, size, *(int(i*size/24) for i in point))
                assert actual == expected, (name, actual, expected)
                assert any(pixel >> 24 for pixel in pixels)
                if name == "left_ptr":
                    assert any(pixel & 0xffffff == 0x102c2a for pixel in pixels)
                    rgba = bytes(channel for pixel in pixels for channel in (
                        pixel >> 16 & 255, pixel >> 8 & 255, pixel & 255, pixel >> 24 & 255))
                    Image.frombytes("RGBa", actual[:2], rgba).convert("RGBA").save(
                        Path(output) / f"xfixes-arrow-{size}.png")
                results.append((name, actual))
        assert lib.XcursorSetTheme(d, c.c_char_p(b"Adwaita"))
        lib.XcursorSetDefaultSize(d, 24)
        original = c.c_ulong(lib.XcursorLibraryLoadCursor(d, b"left_ptr"))
        assert original.value
        x.XDefineCursor(d, root, original)
        x.XSync(d, 0)
        _, pixels = readback()
        assert not any(pixel & 0xffffff == 0x102c2a for pixel in pixels)
        x.XFreeCursor(d, original)
    finally:
        x.XCloseDisplay(d)
    return results
