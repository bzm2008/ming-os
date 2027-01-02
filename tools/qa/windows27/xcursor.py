"""Load production Xcursor files and independently read back the X server sprite."""
from array import array
import ctypes as c
import hashlib
import json
from pathlib import Path
import subprocess

from PIL import Image


class XcursorImages(c.Structure):
    _fields_ = [("nimage", c.c_int), ("images", c.POINTER(c.c_void_p)), ("name", c.c_char_p)]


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
    lib.XcursorLibraryLoadImages.argtypes = [c.c_char_p, c.c_char_p, c.c_int]
    lib.XcursorLibraryLoadImages.restype = c.POINTER(XcursorImages)
    lib.XcursorImagesDestroy.argtypes = [c.POINTER(XcursorImages)]
    lib.XcursorImagesDestroy.restype = None
    lib.XcursorImageLoadCursor.argtypes = [c.c_void_p, c.c_void_p]
    lib.XcursorImageLoadCursor.restype = c.c_ulong
    d = c.c_void_p(x.XOpenDisplay(None))
    assert d
    root = c.c_ulong(x.XDefaultRootWindow(d))
    shapes = {"left_ptr": (3, 2), "text": (12, 12), "pointer": (8, 3), "watch": (12, 12),
              "progress": (3, 2), "ew-resize": (12, 12), "ns-resize": (12, 12),
              "nwse-resize": (12, 12), "nesw-resize": (12, 12), "move": (12, 12)}
    animations = []

    def inspect_frames(name, size, expected, wrapper):
        # XFixes on Xvfb can expose the animated cursor wrapper as a 1x1
        # placeholder. The actual frame cursor resources must still survive
        # libXcursor loading, X11 display and independent pixel readback.
        images = lib.XcursorLibraryLoadImages(name.encode(), b"MingJade", size)
        assert images, (name, size)
        hashes = []
        try:
            assert images.contents.nimage == 12, (name, size, images.contents.nimage)
            for idx in range(images.contents.nimage):
                frame = c.c_ulong(lib.XcursorImageLoadCursor(d, images.contents.images[idx]))
                assert frame.value, (name, size, idx)
                try:
                    x.XDefineCursor(d, root, frame)
                    x.XSync(d, 0)
                    dims, frame_pixels = readback()
                    assert dims == expected, (name, idx, dims, expected)
                    assert any(pixel >> 24 == 255 for pixel in frame_pixels)
                    hashes.append(hashlib.sha256(frame_pixels.tobytes()).hexdigest())
                finally:
                    x.XFreeCursor(d, frame)
            assert len(set(hashes)) == 12, (name, size, "repeated frame")
            animations.append(dict(shape=name, size=size, serverWrapper=wrapper,
                                   frameGeometry=expected, frameSHA256=hashes))
            print("X11 cursor animation", name, size, "wrapper", wrapper,
                  "12 distinct frame readbacks", expected, flush=True)
        finally:
            lib.XcursorImagesDestroy(images)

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
                if name in ("watch", "progress"):
                    assert actual in (expected, (1, 1, 0, 0)), (name, actual, expected)
                    inspect_frames(name, size, expected, actual)
                    results.append((name, {"wrapper": actual, "individualFrames": 12}))
                    continue
                assert actual == expected, (name, actual, expected)
                assert any(pixel >> 24 for pixel in pixels)
                if name == "left_ptr":
                    assert any(pixel & 0xffffff == 0x102c2a for pixel in pixels)
                    rgba = bytes(channel for pixel in pixels for channel in (
                        pixel >> 16 & 255, pixel >> 8 & 255, pixel & 255, pixel >> 24 & 255))
                    Image.frombytes("RGBa", actual[:2], rgba).convert("RGBA").save(
                        Path(output) / f"xfixes-arrow-{size}.png")
                results.append((name, actual))
        assert len(animations) == 6
        (Path(output) / "animation-frames.json").write_text(json.dumps(animations, indent=2) + "\n")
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
