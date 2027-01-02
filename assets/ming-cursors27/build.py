#!/usr/bin/env python3
"""Build MingJade Xcursor assets in an image staging tree. No X server required."""
import argparse
import math
from pathlib import Path
import struct
import tempfile

from PIL import Image, ImageDraw

SIZES = (16, 20, 24, 28, 32, 36, 40, 48, 64, 72, 96, 128)
# Pixel centres on a 24px square. Aliases share the same shape and hot spot.
SHAPES = {
    "left_ptr": ((3, 2), "default arrow top_left_arrow"),
    "xterm": ((12, 12), "text ibeam"),
    "hand2": ((8, 3), "pointer hand hand1 pointing_hand"),
    "watch": ((12, 12), "wait"),
    "left_ptr_watch": ((3, 2), "progress half-busy"),
    "ew-resize": ((12, 12), "e-resize w-resize col-resize sb_h_double_arrow left_side right_side size_hor h_double_arrow"),
    "ns-resize": ((12, 12), "s-resize n-resize row-resize sb_v_double_arrow top_side bottom_side size_ver v_double_arrow"),
    "nwse-resize": ((12, 12), "nw-resize se-resize top_left_corner bottom_right_corner size_fdiag"),
    "nesw-resize": ((12, 12), "ne-resize sw-resize top_right_corner bottom_left_corner size_bdiag"),
    "fleur": ((12, 12), "all-scroll move size_all"),
}
INK = "#102c2a"
RIM = "#ffffff"
JADE = "#46d5ae"


def render(name, size, frame=0):
    # Supersampling also keeps the light outer edge intact at 16px.
    unit = 6 * size / 24
    canvas = Image.new("RGBA", (size * 6, size * 6))
    pen = ImageDraw.Draw(canvas)

    def point(x, y):
        return round(x * unit), round(y * unit)

    def stroke(points, width, color):
        coords = [point(*p) for p in points]
        pen.line(coords, fill=color, width=round(width * unit), joint="curve")
        for x, y in (points[0], points[-1]):
            r = width / 2
            pen.ellipse([point(x-r, y-r), point(x+r, y+r)], fill=color)

    def outline(points, fill, border):
        pen.polygon([point(*p) for p in points], fill=fill)
        stroke(points + points[:1], 2, border)
        pen.polygon([point(*p) for p in points], fill=fill)

    if name in ("left_ptr", "left_ptr_watch"):
        outline([(3.3, 2.2), (17.1, 13.8), (11.3, 14.1), (14.2, 20.3),
                 (10.8, 21.8), (7.9, 15.5), (3.3, 19.6)], INK, RIM)
        pen.polygon([point(5.1, 7), point(11.4, 12.3), point(8.6, 12.5)], fill=JADE)
    elif name == "xterm":
        for width, color in ((4, RIM), (2, INK)):
            for axis in (3, 21):
                stroke([(8, axis), (16, axis)], width, color)
            stroke([(12, 3), (12, 21)], width, color)
    elif name == "hand2":
        outline([(8.4, 2.5), (9.7, 2.9), (10.1, 4.4), (10.1, 9),
                 (12.5, 8.7), (14.2, 9.6), (16.5, 9.5), (18.1, 10.7),
                 (20, 11.4), (20.5, 14.8), (19, 21.4), (9.4, 21.4),
                 (3.2, 13.2), (3.6, 11.8), (5, 11.3), (7, 13.2),
                 (7, 4.1), (7.4, 3)], RIM, INK)
        for x, y in ((10, 9), (13.4, 9), (16.7, 10.1)):
            stroke([(x, y), (x, 12.6)], 1.3, INK)
        stroke([(10.5, 19.3), (17.4, 19.3)], 1.8, "#00866b")
    elif name not in ("watch", "left_ptr_watch"):
        axes = {"ew-resize": (0,), "ns-resize": (90,), "nwse-resize": (45,),
                "nesw-resize": (-45,), "fleur": (0, 90)}[name]
        for width, color in ((3.8, RIM), (1.9, INK)):
            for angle in axes:
                a = math.radians(angle)
                def rot(x, y):
                    return (12 + x*math.cos(a) - y*math.sin(a),
                            12 + x*math.sin(a) + y*math.cos(a))
                stroke([rot(-9, 0), rot(9, 0)], width, color)
                for sign in (-1, 1):
                    stroke([rot(sign*5.7, -3.3), rot(sign*9, 0), rot(sign*5.7, 3.3)], width, color)
    if name in ("watch", "left_ptr_watch"):
        center, radius = (12, 8) if name == "watch" else (17.4, 3.6)
        for width, color, sweep in ((5.0, RIM, 360), (3.1, INK, 360), (1.8, JADE, 108)):
            r = radius + width/2
            pen.arc([point(center-r, center-r), point(center+r, center+r)],
                    frame * 30, frame * 30 + sweep, fill=color, width=round(width * unit))
    return canvas.resize((size, size), Image.Resampling.LANCZOS)


def hot(name, size):
    return tuple(round(p * size / 24) for p in SHAPES[name][0])


def cursor(name):
    # Xcursor v1: little-endian TOC, image chunks, premultiplied BGRA bytes.
    kind = 0xfffd0002
    frames = 12 if name in ("watch", "left_ptr_watch") else 1
    count = len(SIZES) * frames
    header = bytearray(struct.pack("<4I", 0x72756358, 16, 0x10000, count))
    chunks = bytearray()
    for size in SIZES:
        for frame in range(frames):
            header.extend(struct.pack("<3I", kind, size, 16 + count*12 + len(chunks)))
            chunks.extend(struct.pack("<9I", 36, kind, size, 1, size, size,
                                      *hot(name, size), 90 if frames > 1 else 0))
            red, green, blue, alpha = render(name, size, frame).convert("RGBa").split()
            chunks.extend(Image.merge("RGBA", (blue, green, red, alpha)).tobytes())
    return header + chunks


def write(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(data)
    tmp = Path(f.name)
    try:
        tmp.chmod(0o644)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def build(icons):
    theme = icons / "MingJade"
    target = theme / "cursors"
    if theme.is_symlink() or target.is_symlink():
        raise ValueError("Refusing a linked theme destination")
    target.mkdir(parents=True, exist_ok=True)
    write(theme / "index.theme", ("[Icon Theme]\nName=Ming Jade\nName[zh_CN]=青玉\n"
                                  "Comment=Ming OS pointer theme\nInherits=Adwaita\n").encode())
    for name, (_, aliases) in SHAPES.items():
        write(target / name, cursor(name))
        for alias in aliases.split():
            link = target / alias
            if link.is_symlink() and str(link.readlink()) == name:
                continue
            link.symlink_to(name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("icons", type=Path, help="image staging directory ending in usr/share/icons")
    build(parser.parse_args().icons)
