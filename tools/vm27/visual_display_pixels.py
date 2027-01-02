"""Geometry measured in final QMP RGB frames (all boxes use exclusive right/bottom)."""
import re

from PIL import Image, ImageChops

from interaction_gui import blue, difference, green, visible
import qinglan_pixels as ql
from update_fixture import require
from update_gui import color, ocr
from visual_display_guest import BASE, SMALL


PANEL = (23, 61, 55)
FOOTER = (32, 73, 66)
FIELD = (48, 84, 77)
FOCUS = (109, 215, 174)
INK = (235, 255, 247)
QUERY = '2684'


def counts(im):
    """Fixed palette counts only for an unsuccessful post-login stage. No diagnostic frame."""
    area = (0, 0, *im.size)
    return {name: color(im, area, rgb, tolerance)[1] for name, rgb, tolerance in (
        ('panel', PANEL, 2), ('footer', FOOTER, 2), ('field', FIELD, 3),
        ('focus', FOCUS, 7), ('light_text', INK, 12), ('black', (0, 0, 0), 2))}


def mask(image, rgb, tolerance=3):
    r, g, b = ImageChops.difference(image, Image.new('RGB', image.size, rgb)).split()
    return ImageChops.lighter(r, ImageChops.lighter(g, b)).point(
        lambda value: 255 if value <= tolerance else 0)


def spans(binary, box, horizontal, threshold, length):
    """Contiguous ranges with enough foreground evidence in each column or row."""
    x, y, right, bottom = box
    lo, hi = (x, right) if horizontal else (y, bottom)
    result, first = [], None
    for i in range(lo, hi+1):
        area = (i, y, i+1, bottom) if horizontal else (x, i, right, i+1)
        if i < hi and binary.crop(area).histogram()[255] >= threshold:
            if first is None:
                first = i
        elif first is not None:
            if i - first >= length:
                result.append((first, i))
            first = None
    return result


def base_desktop(im):
    if im.size != BASE or not visible(im):
        return False
    if ql.dock_tab(im):
        return ql.desktop_icons(im) and ql.light_lite(im)
    return known_icons(im)


def known_icons(im):
    return (blue(im, (34, 28, 112, 94)) > 650
            and blue(im, (34, 136, 112, 205)) > 1250
            and green(im, (34, 244, 112, 323)) > 1250)


def dark_desktop(im, plan):
    if im.size not in (BASE, SMALL) or not known_icons(im):
        return False
    # The previous folder's plain tab and the new folder's paper inset
    # are mutually exclusive. Never accept just a blue/green placeholder.
    legacy = color(im, (45, 34, 103, 85), (8, 116, 218), 3)[1] >= 140
    if not legacy and not (ql.desktop_icons(im, enlarged=True)
                           and ql.dock_icons(im, plan.center(0), plan.center(8), plan.icon)):
        return False
    x, y, w, h = plan.left
    return (color(im, (x+26, y+1, x+w-26, y+5), (34, 64, 59), 10)[1] > 265
            and color(im, (x, y, x+55, y+h), (130, 214, 212), 5)[1] > 58
            and color(im, (plan.right[0]+90, y, im.width-40, y+h), INK, 12)[1] > 96)


def desktop(im, plan):
    require(dark_desktop(im, plan), 'unexpected dark desktop')
    measured = dock(im, plan)
    x, y, width, height = plan.right
    clock, count = color(im, (x+width-143, y+3, x+width-44, y+height-3), INK, 12)
    require(count > 100 and clock[3]-clock[1] >= 18, 'tray clock did not grow')
    return dict(dock=measured, tray_ink_bounds=clock)


def dock(im, plan):
    """Find glass insets independently. Avoid rounded corners, shadows and app glyphs."""
    require(im.size == plan.monitor[2:], 'unexpected guest resolution')
    bar = mask(im, (34, 64, 59), 10)
    samples = []
    for x, y, width, height in (plan.left, plan.middle, plan.right):
        right, bottom = x + width, y + height
        strip = (x+27, y-5, right-27, bottom+5)
        rows = spans(bar, strip, False, (width-54)*.73, 2)
        cols = spans(bar, (x-6, y+1, right+6, bottom-1), True, 19, 3)
        require(rows and cols, 'missing glass support')
        bounds = (cols[0][0], rows[0][0], cols[-1][1], rows[-1][1])
        require(all(abs(a-b) <= 6 for a, b in zip(bounds, (x, y, right, bottom))),
                'glass size or placement differs from compact layout')
        require(bounds[1] >= 6 and im.height-bounds[3] >= 9, 'Dock outside work area')
        samples.append(bounds)
    require(samples[0][0] >= 7 and im.width-samples[-1][2] >= 7
            and all(right[0] - left[2] >= 7 for left, right in zip(samples, samples[1:])),
            'Dock segments overlap or touch the screen edge')
    x, y, w, h = plan.middle
    require(blue(im, (x+8, y, x+51, y+h)) > 150, 'missing Files icon in center Dock')
    return samples


def panel(im, plan, menu):
    """Measure visible fill, excluding GTK's transparent surface and compositor shadow."""
    area = (0, 0, im.width, plan.left[1])
    painted = mask(im, PANEL, 2)
    xs = spans(painted, area, True, 24, 300)
    ys = spans(painted, area, False, 31, 300)
    require(len(xs) == len(ys) == 1, 'missing, split or stacked popup')
    x, right = xs[0]
    y, bottom = ys[0]
    if menu:
        # The footer has its own fill and a 1px separator across the full panel width.
        footer = mask(im, FOOTER, 2)
        footer_rows = spans(footer, (x, bottom-3, right, plan.left[1]), False, 235, 40)
        require(len(footer_rows) == 1 and abs(footer_rows[0][0]-bottom) <= 4,
                'missing or displaced menu footer')
        bottom = footer_rows[0][1]
    width = plan.panel_width if menu else plan.center_width
    side = x if menu else im.width - right
    gap = plan.left[1] - bottom
    require(abs(right-x-width) <= 8 and abs(side-plan.panel_left) <= 5
            and min(x, im.width-right, y) >= 10 and bottom-y >= 445
            and 9 <= gap <= 22, 'popup edge, width or Dock gap')
    black = color(im, (0, 0, *im.size), (0, 0, 0), 2)[1]
    require(black < 1000, 'unexpected opaque black background')
    return x, y, right, bottom


def uncovered(im, reference, bounds, menu):
    x, _, right, _ = bounds
    region = ((right+52, 214, im.width-20, im.height-102) if menu
              else (124, 214, x-52, im.height-102))
    delta = difference(im, reference, region)
    require(delta < 1.5, 'other popup or changed wallpaper behind panel')
    return delta


def search(im, bounds):
    x, y, right, bottom = bounds
    # Use the two long horizontal focus strokes. Nearby link glyphs can share the accent.
    stroke = mask(im, FOCUS, 7)
    lines = spans(stroke, (x+5, y+5, right-5, y+109), False, (right-x)*.65, 1)
    require(len(lines) == 2, 'missing search focus outline')
    t, b = lines[0][0], lines[1][1]
    edges = spans(stroke, (0, t, im.width, b), True, 8, 1)
    require(len(edges) == 2, 'search edges not visible')
    l, r = edges[0][0], edges[1][1]
    search_box = l, t, r, b
    ring = stroke.crop(search_box).histogram()[255]
    require(ring > 850 and 39 <= b-t <= 76 and b < bottom-285
            and all(16 <= value <= 30 for value in (l-x, right-r, t-y))
            and color(im, search_box, FIELD, 5)[1] > (b-t)*(r-l)*.5,
            'missing or clipped focused search field')
    return search_box


def menu(im, plan, reference):
    bounds = panel(im, plan, True)
    region = search(im, bounds)
    l, _, _, b = region
    heading, count = color(im, (l, b+8, l+165, b+73), INK, 15)
    require(count >= 270 and heading[3]-heading[1] >= 23, 'menu heading did not grow')
    return dict(panel=bounds, search=region, heading_ink_bounds=heading, dock=dock(im, plan),
                outside_delta=uncovered(im, reference, bounds, True))


def match_menu(im, plan):
    return (im.size == plan.monitor[2:]
            and color(im, (24, 60, 790, 300), FOCUS, 7)[1] > 850
            and color(im, (32, 260, 760, 572), PANEL, 2)[1] > 43000)


def query_change(im, empty, search_box):
    l, t, r, b = search_box
    return (im.size == empty.size and difference(im, empty, (l+33, t+3, l+305, b-3)) > 6
            and difference(im, empty, (l, b+12, r, b+310)) > 2)


def verify_query(im, empty, plan, proof):
    bounds, box = proof['panel'], proof['search']
    require(panel(im, plan, True) == bounds and search(im, bounds) == box
            and query_change(im, empty, box), 'layout changed or query did not filter results')
    x, y, _, b = box
    # Read only our four-digit synthetic query, excluding the search and clear icons.
    region = (x+33, y+3, x+148, b-3)
    ink, count = color(im, region, INK, 24)
    require(count > 110 and ink[3]-ink[1] >= 18 and ink[2]-ink[0] >= 52,
            'input text absent or not enlarged')
    text = im.crop(region).convert('L').point(lambda c: 255 if c < 145 else 0)
    for mode in (7, 8, 13):
        if QUERY in re.sub('[^0-9]', '', ocr(text, (0, 0, *text.size), 'eng', mode, 3)):
            return dict(query_read_back=True, ink=ink)
    raise RuntimeError('synthetic query not recognized')


def match_center(im, plan):
    if im.size != plan.monitor[2:]:
        return False
    area = (im.width-625, 172, im.width-32, im.height-137)
    return (color(im, area, FIELD, 3)[1] > 64000 and color(im, area, PANEL, 2)[1] > 16384
            and color(im, (25, 60, 790, 300), FOCUS, 7)[1] < 180)


def center(im, plan, reference):
    bounds = panel(im, plan, False)
    x, y, r, b = bounds
    mid = (x+r)//2
    fill = ImageChops.lighter(mask(im, FIELD), mask(im, (8, 121, 94)))
    fill = ImageChops.lighter(fill, mask(im, (66, 105, 96)))
    heading, count = color(im, (x+15, y+15, x+215, y+83), INK, 18)
    require(count > 240 and heading[3]-heading[1] >= 24, 'missing enlarged control heading')
    rows = spans(fill, (x+18, y+50, r-18, b-8), False, 175, 58)
    require(len(rows) >= 3 and rows[0][0] > heading[3]+3, 'shortcut grid incomplete')
    tiles = []
    for top, bottom in rows[:3]:
        cols = spans(fill, (x+10, top, r-10, bottom), True, 16, 190)
        require(len(cols) == 2 and cols[0][1]+6 <= cols[1][0] and
                cols[0][1] < mid < cols[1][0], 'shortcut columns touching or missing')
        for left, right in cols:
            require(color(im, (left+22, top, right, bottom), INK, 24)[1] >= 55,
                    'missing shortcut text')
            tiles.append((left, top, right, bottom))
    meters = spans(fill, (x+18, rows[2][1]+4, r-18, b-12), False, 70, 34)
    bands = rows[:3] + meters
    require(len(meters) == 2 and all(a[1]+5 <= c[0] for a, c in zip(bands, bands[1:])),
            'shortcut and device rows not separated')
    return dict(panel=bounds, tiles=tiles, meter_rows=meters, heading_ink_bounds=heading,
                dock=dock(im, plan), outside_delta=uncovered(im, reference, bounds, False))
