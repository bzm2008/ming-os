"""Offline visual comparison from the production C rasterizer and Xcursor files."""
import ctypes as ct
import importlib.util
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

from PIL import Image, ImageDraw

root = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location("cursor_builder", root / "assets/ming-cursors27/build.py")
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)


class Style(ct.Structure):
    _fields_ = [("dark", ct.c_bool), ("contrast", ct.c_bool), ("quiet", ct.c_bool), ("height", ct.c_int)]


def luminance(color):
    v = [n / 255 for n in color[:3]]
    rgb = [n / 12.92 if n <= .04045 else ((n + .055) / 1.055) ** 2.4 for n in v]
    return sum(n * k for n, k in zip(rgb, (.2126, .7152, .0722)))


def contrast(first, second):
    a, b = sorted((luminance(first), luminance(second)))
    return (b + .05) / (a + .05)


def glyphs(wm, output):
    with tempfile.TemporaryDirectory() as temp:
        binary = Path(temp) / "jade.so"
        subprocess.run(["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-pedantic", "-O2",
                        "-fPIC", "-shared", "-I", str(wm / "include"), str(wm / "src/jade.c"),
                        "-o", str(binary)], check=True)
        lib = ct.CDLL(str(binary))
    lib.jade_render.argtypes = [Style, ct.c_int, ct.c_bool, ct.c_bool, ct.c_bool, ct.c_bool,
                                ct.POINTER(ct.c_uint32)]
    lib.jade_render.restype = None
    lib.jade_hit.argtypes = [Style, ct.c_int, ct.c_int, ct.c_int]
    lib.jade_surface.argtypes = lib.jade_title.argtypes = [Style, ct.c_bool]
    canvas = Image.new("RGB", (720, 426), "#fafafa")
    draw = ImageDraw.Draw(canvas)
    minimum, text_min = 100, 100
    count = 0
    for col, label in enumerate(("Rest", "Hover", "Press", "Restore", "Inactive")):
        draw.text((119 + col * 120, 14), label, fill="#1f3635")
    for row, (dark, hc, quiet) in enumerate([(d, h, q) for d in (0, 1) for h, q in ((0, 1), (0, 0), (1, 0))]):
        style = Style(dark, hc, quiet, 54)
        y = 36 + row * 64
        draw.text((10, y+18), ("Quiet" if quiet else "HC" if hc else "Jade") + (" / dark" if dark else ""),
                  fill="#1f3635")
        for col, (active, hover, pressed, restore) in enumerate(((1, 0, 0, 0), (1, 1, 0, 0),
                                                               (1, 1, 1, 0), (1, 0, 0, 1), (0, 0, 0, 0))):
            x = 108 + col * 120
            bg = lib.jade_surface(style, active)
            title = lib.jade_title(style, active)
            rgb = lambda color: tuple(color >> shift & 255 for shift in (16, 8, 0))
            text_min = min(text_min, contrast(rgb(bg), rgb(title)))
            draw.rectangle((x, y, x+119, y+53), fill=rgb(bg))
            for button in (3, 2, 1):
                raw = (ct.c_uint32 * (40 * 40))()
                lib.jade_render(style, button, restore, active, hover, pressed, raw)
                icon = Image.frombytes("RGB", (40, 40), bytes(raw), "raw", "BGRX")
                canvas.paste(icon, (x + (3-button)*40, y + 7))
                inner = icon.getpixel((20, 9))
                ratio = max(contrast(inner, color) for color in set(icon.getdata()))
                minimum = min(minimum, ratio)
                count += 1
    assert minimum >= 3 and text_min >= 4.5, (minimum, text_min)
    canvas.save(output / "jade-compare.png")
    for height in (28, 34, 42, 48, 54):
        style = Style(False, False, False, height)
        size = min(height, 40)
        for width in (28, 32, 64, 100, 320, 1920):
            for x in range(-1, width + 1):
                slot = (width - 5 - x) // size + 1
                valid = slot if 1 <= slot <= 3 and width - 4 - slot * size >= 0 else 0
                for y in (-1, 0, height // 2, height - 1, height):
                    assert lib.jade_hit(style, width, x, y) == (valid if 0 <= y < height else 0)
    return dict(spriteSamples=count, symbolContrast=round(minimum, 2), titleContrast=round(text_min, 2))


def cursors(icons, output):
    canvas = Image.new("RGB", (960, 334), "#edf8f5")
    ImageDraw.Draw(canvas).rectangle((0, 167, 959, 333), fill="#183833")
    count = 0
    for i, (name, (_, aliases)) in enumerate(builder.SHAPES.items()):
        src = icons / "MingJade/cursors" / name
        for alias in aliases.split():
            assert (src.parent / alias).samefile(src)
        data = src.read_bytes()
        magic, length, version, n = struct.unpack_from("<4I", data)
        assert (magic, length, version) == (0x72756358, 16, 0x10000)
        animated = name in ("watch", "left_ptr_watch")
        assert n == len(builder.SIZES) * (12 if animated else 1)
        seen = set()
        for j in range(n):
            kind, size, start = struct.unpack_from("<3I", data, 16 + j * 12)
            assert kind == 0xfffd0002
            fields = struct.unpack_from("<9I", data, start)
            assert fields == (36, kind, size, 1, size, size, *builder.hot(name, size), 90 if animated else 0)
            raw = data[start+36:start+36+size*size*4]
            assert len(raw) == size * size * 4
            assert all(max(pixel[:3]) <= pixel[3] for pixel in struct.iter_unpack("4B", raw))
            if size not in seen and size in (24, 48, 96):
                icon = builder.render(name, size)
                if name in ("left_ptr", "hand2", "left_ptr_watch"):
                    assert icon.getpixel(builder.hot(name, size))[3] > 120
                for top in (0, 167):
                    canvas.paste(icon, (i*96 + (96-size)//2, top+{24:0, 48:24, 96:71}[size]), icon)
            seen.add(size)
            count += 1
        assert seen == set(builder.SIZES)
    canvas.save(output / "cursor-compare.png")
    return dict(cursorFrames=count, cursorSizes=builder.SIZES, cursorShapes=list(builder.SHAPES))


if __name__ == "__main__":
    output = Path(sys.argv[1])
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as temp:
        icons = Path(temp)
        builder.build(icons)
        builder.build(icons)
        evidence = dict(**glyphs(root / "desktop/wm", output), **cursors(icons, output))
        (output / "sprites.json").write_text(json.dumps(evidence, indent=2) + "\n")
        print(evidence)
