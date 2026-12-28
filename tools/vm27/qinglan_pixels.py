"""Read the distinctive marks of the approved Qinglan icons in QMP RGB frames.

All points for one glyph share a scale and translation. Flat colour alone, a
different application in the same slot or a matching logo elsewhere must fail.
"""
from update_gui import color, center


# Positions in the original 100-unit SVG viewBox. Use only interior pixels,
# never an antialiased boundary. Match the gradients as well as the details.
FEATURES = {
    "files": (
        (24, 23, "196ec9", 13), (33, 23, "196ec9", 13),  # folder tab
        (25, 36, "d9f1ff", 22), (41, 36, "d9f1ff", 22),  # inset paper
        (28, 53, "48a6f3", 15), (74, 70, "3592ea", 15)),
    "browser": (
        (27, 29, "2b90e4", 18), (77, 33, "297fe2", 17),
        (48, 46, "f5fdff", 26), (67, 43, "f5fdff", 29),  # sails
        (76, 63, "45d2d5", 21), (55, 71, "45d2d5", 21),  # turquoise wave
        (60, 84, "265ddd", 17)),
    "store": (
        (50, 34, "18ae88", 14), (20, 65, "0d9d7c", 14),
        (32, 58, "f4fffb", 25), (68, 58, "f4fffb", 25),  # M stems
        (50, 49, "11a381", 16), (50, 65, "f4fffb", 30),  # notch and vertex
        (74, 84, "00896f", 14)),
    "gear": (
        (50, 50, "17a9aa", 6), (50, 19, "657f91", 18),
        (19, 50, "5c7587", 18), (81, 50, "526b7f", 18),
        (50, 81, "486276", 18), (26, 26, "677f91", 18), (74, 74, "466175", 18)),
}


def glyph(image, name, origin, size):
    """Return whether all features coincide within a single raster rounding offset."""
    cx, cy = origin
    if not (size / 2 <= cx <= image.width - size / 2 and size / 2 <= cy <= image.height - size / 2):
        return False
    pixels = image.load() if image.mode in ("RGB", "RGBA") else image.convert("RGB").load()
    for dx, dy in ((0, 0), (-1, 0), (0, -1), (-1, -1), (1, 0), (0, 1), (1, 1), (1, -1), (-1, 1)):
        for u, v, rgb, tolerance in FEATURES[name]:
            x = cx + dx + round((u - 50) * size / 100)
            y = cy + dy + round((v - 50) * size / 100)
            if any(abs(a-b) > tolerance for a, b in zip(pixels[x, y][:3], bytes.fromhex(rgb))):
                break
        else:
            return True
    return False


def desktop_icons(image, enlarged=False):
    # Larger text moves the image up by two pixels inside each fixed cell.
    y = 60 if enlarged else 62
    return all(glyph(image, name, (74, y + 110*i), 55)
               for i, name in enumerate(("files", "browser", "store")))


def dock_icons(image, first, gear, size):
    """Use the contiguous first three pinned apps and the far-side gear."""
    x, y = first
    stride = size + 12
    return (glyph(image, "files", first, size)
            and glyph(image, "browser", (x + stride, y), size)
            and glyph(image, "store", (x + 2 * stride, y), size)
            and glyph(image, "gear", gear, size))


def pinned_browser(image, plan):
    """One running browser on the supplied ten-item default Dock.

    Verify four unshifted icons and the only running indicator. This
    distinguishes a running pinned sail from a detached Firefox icon,
    even on the classic left-anchored Dock where other icons do not move.
    """
    return only_running_pin(image, plan, 1)


def only_running_pin(image, plan, index):
    if not dock_icons(image, plan.center(0), plan.center(8), plan.icon):
        return False
    left, top, width, height = plan.middle
    x, y = plan.center(index)
    mark, pixels = color(image, (left+2, y+19, left+width-2, top+height-1), (0, 125, 101), 8)
    return (8 <= mark[2]-mark[0] <= 18 and 3 <= mark[3]-mark[1] <= 6
            and abs(center(mark)[0]-x) <= 2 and abs(center(mark)[1]-(y+23)) <= 2
            and 25 <= pixels <= 72)


def dock_tab(image):
    """Find a normal-density Dock even while an extra running app shifts it."""
    if image.size != (1280, 800):
        return 0
    # Independent of current running window count. The first slot moves
    # left in 25px half-steps until the right tray constrains the segment.
    for first in (409, 384, 359, 334, 294, 244):
        if not dock_icons(image, (first, 754), (first + 412, 754), 38):
            continue
        bounds, count = color(image, (first-19, 737, first+19, 754), (25, 110, 201), 10)
        if (90 <= count <= 155 and 29 <= bounds[2]-bounds[0] <= 36
                and 8 <= bounds[3]-bounds[1] <= 13 and abs(first - center(bounds)[0]) <= 2):
            return count
    return 0


def light_lite(image):
    """Check three interior samples on the same unoccluded 94% strip.

    An arbitrary wallpaper can contribute 0–16 values to each RGB channel.
    The central green tint and both ends distinguish lite from full/solid.
    """
    if image.size != (1280, 800):
        return False
    for x, rgb in ((45, (212, 238, 226)), (100, (190, 233, 222)), (145, (193, 228, 228))):
        for y in (729, 730, 731):
            if not all(-3 <= actual-base <= 19 for actual, base in zip(image.getpixel((x, y))[:3], rgb)):
                return False
    return True


def compact_gear_core(image, bounds, count):
    """Check the complete 8x8 center painted by the GL renderer, not a smaller generic blob."""
    x, y, right, bottom = bounds
    if (right-x, bottom-y, count) != (8, 8, 52):
        return False
    # D04 on the 1280x800 virtual display (52214426904). The same
    # full-size seven-feature icon, label, field, and page checks follow.
    rows = ('00111100', '01111110', '11111111', '11111111',
            '11111111', '11111111', '01111110', '00111100')
    sample = image.crop(bounds).convert('RGB')
    return all((max(abs(a-b) for a,b in zip(sample.getpixel((u,v)),(23,169,170))) <= 8) == (bit=='1')
               for v,row in enumerate(rows) for u,bit in enumerate(row))


def settings_header(image):
    """Locate the wide 100% layout from its 34px gear, title and search field."""
    bounds, count = color(image, (0, 0, 220, 140), (23, 169, 170), 8)
    original = (56 <= count <= 81 and 8 <= bounds[2]-bounds[0] <= 11 and 8 <= bounds[3]-bounds[1] <= 11)
    if not original and not compact_gear_core(image,bounds,count):
        return None
    cx, cy = center(bounds)
    if not glyph(image, "gear", (cx, cy), 34):
        return None
    x, y = cx-39, cy-37
    if x < 0 or y < 0 or x + 900 > image.width or y + 610 > image.height:
        return None
    for text, background in (((48, 49, 52), (241, 245, 244)), ((231, 238, 233), (26, 53, 48))):
        title, ink = color(image, (x+60, y+16, x+160, y+59), text, 15)
        field, area = color(image, (x+310, y+8, x+676, y+68), background, 1)
        if (240 <= ink <= 580 and 72 <= title[2]-title[0] <= 83 and 17 <= title[3]-title[1] <= 23
                and 9600 <= area <= 12600 and 300 <= field[2]-field[0] <= 318
                and 38 <= field[3]-field[1] <= 44 and abs(center(field)[1]-cy) <= 2
                and abs(center(field)[0] - (x+483)) <= 3):
            return x, y
    return None


def brand(image, kind, origin):
    """The 30px application mark is inside its left rail, beside the title."""
    x, y = origin
    cx, cy = (37, 32) if kind == "files" else (38, 37)
    return any(glyph(image, kind, (x + cx + dx, y + cy + dy), 30)
               for dx in (-2, 0, 2) for dy in (-2, 0, 2))
