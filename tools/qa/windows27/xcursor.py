"""Load the compiled theme through libXcursor and read back X server pixels."""
import ctypes as c
import subprocess
from ctypes import c_int, c_ulong, c_void_p, c_char_p, c_ushort, c_short
from pathlib import Path

from PIL import Image


class Cursor(c.Structure):
    _fields_ = [("x", c_short), ("y", c_short), ("width", c_ushort), ("height", c_ushort),
                ("xhot", c_ushort), ("yhot", c_ushort), ("serial", c_ulong), ("pixels", c.POINTER(c_ulong))]


def exercise(output):
    x = c.CDLL("libX11.so.6")
    lib = c.CDLL("libXcursor.so.1")
    fixes = c.CDLL("libXfixes.so.3")
    x.XOpenDisplay.restype = c_void_p
    x.XDefaultRootWindow.restype = c_ulong
    lib.XcursorLibraryLoadCursor.argtypes = [c_void_p, c_char_p]
    lib.XcursorLibraryLoadCursor.restype = c_ulong
    fixes.XFixesGetCursorImage.restype = c.POINTER(Cursor)
    d = c_void_p(x.XOpenDisplay(None))
    assert d
    root = c_ulong(x.XDefaultRootWindow(d))
    shapes = {"left_ptr": (3, 2), "text": (12, 12), "pointer": (8, 3), "watch": (12, 12),
              "progress": (3, 2), "ew-resize": (12, 12), "ns-resize": (12, 12),
              "nwse-resize": (12, 12), "nesw-resize": (12, 12), "move": (12, 12)}
    results = []
    try:
        x.XWarpPointer(d, 0, root, 0, 0, 0, 0, 48, 48)
        x.XSync(d, 0)
        for theme, size in (("MingJade", 48), ("Adwaita", 24), ("MingJade", 24)):
            subprocess.run(["assets/ming-cursors27/apply-session", theme, str(size)], check=True, timeout=5)
            lines = subprocess.check_output(["xrdb", "-query"], text=True, timeout=3)
            resources = dict(line.split(":", 1) for line in lines.splitlines() if ":" in line)
            assert resources["Xcursor.theme"].strip() == theme
            assert resources["Xcursor.size"].strip() == str(size)
            pointer = fixes.XFixesGetCursorImage(d)
            assert pointer
            info = pointer.contents
            if theme == "MingJade":
                assert (info.width, info.xhot, info.yhot) == (size, size // 8, size // 12)
            x.XFree(c.cast(pointer, c_void_p))
        for size in [24, 48, 96]:
            lib.XcursorSetDefaultSize(d, c_int(size))
            for name, point in shapes.items():
                cursor = c_ulong(lib.XcursorLibraryLoadCursor(d, name.encode()))
                assert cursor.value, name
                x.XDefineCursor(d, root, cursor)
                x.XSync(d, 0)
                pointer = fixes.XFixesGetCursorImage(d)
                assert pointer
                try:
                    info = pointer.contents
                    actual = (info.width, info.height, info.xhot, info.yhot)
                    expected = (size, size, *(int(i*size/24) for i in point))
                    assert actual == expected, (name, actual, expected)
                    pixels = info.pixels[:size*size]
                    assert any(pixel >> 24 for pixel in pixels)
                    if name == "left_ptr":
                        assert any(pixel & 0xffffff == 0x102c2a for pixel in pixels)
                        rgba = bytes(channel for pixel in pixels for channel in (
                            pixel >> 16 & 255, pixel >> 8 & 255, pixel & 255, pixel >> 24 & 255))
                        Image.frombytes("RGBa", actual[:2], rgba).convert("RGBA").save(
                            Path(output) / f"xfixes-arrow-{size}.png")
                    results.append((name, actual))
                finally:
                    x.XFree(c.cast(pointer, c_void_p))
                    x.XFreeCursor(d, cursor)
        lib.XcursorSetTheme(d, c_char_p(b"Adwaita"))
        lib.XcursorSetDefaultSize(d, 24)
        original = c_ulong(lib.XcursorLibraryLoadCursor(d, b"left_ptr"))
        assert original.value
        x.XDefineCursor(d, root, original)
        x.XSync(d, 0)
        pointer = fixes.XFixesGetCursorImage(d)
        assert pointer
        info = pointer.contents
        assert not any(pixel & 0xffffff == 0x102c2a for pixel in info.pixels[:info.width*info.height])
        x.XFree(c.cast(pointer, c_void_p))
        x.XFreeCursor(d, original)
    finally:
        x.XCloseDisplay(d)
    return results
