"""Pixel witnesses for a distinctive synthetic magenta client on separate outputs."""
from PIL import ImageChops


def contains(outer, inner):
    x, y, w, h = outer
    xx, yy, ww, hh = inner
    return x <= xx and y <= yy and xx + ww <= x + w and yy + hh <= y + h


def box(rect):
    x, y, w, h = rect
    return x, y, x + w, y + h


def anchor(monitor, icon):
    if (8 <= icon[2] <= 256 and 8 <= icon[3] <= 256 and contains(monitor, icon)):
        return tuple(icon), "published-dock"
    x, y, w, h = monitor
    edge = 64 if h >= 1200 else 44
    return (x + (w - edge)//2, y + h - edge - 10, edge, edge), "own-monitor-fallback"


def evidence(image, vacant, monitor, target):
    """A spatial color-change mask, independent of unrelated taskbar animations."""
    difference = ImageChops.difference(image, vacant)
    red_delta, green_delta, blue_delta = difference.split()
    delta = ImageChops.lighter(ImageChops.lighter(red_delta, green_delta), blue_delta)
    red, green, blue = image.split()
    signature = ImageChops.subtract(ImageChops.darker(red, blue), green)
    threshold = lambda value: 255 if value >= 11 else 0
    mask = ImageChops.multiply(delta.point(threshold), signature.point(threshold))
    local = mask.crop(box(monitor))
    bbox = local.getbbox()
    if bbox:
        bbox = [bbox[0]+monitor[0], bbox[1]+monitor[1], bbox[2]+monitor[0], bbox[3]+monitor[1]]
    # The disappearing/reappearing client must leave recognizable pixels in
    # the lowest part of its own monitor and near the selected anchor.
    tx, ty, tw, th = target
    cx = tx + tw//2
    mx, my, mw, mh = monitor
    corridor = (max(mx, cx-120), max(my, ty-155), min(mx+mw, cx+120), min(my+mh, ty+th+5))
    hits = mask.crop(corridor).histogram()[255] if corridor[2] > corridor[0] and corridor[3] > corridor[1] else 0
    return {"body_pixels": local.histogram()[255], "body_bbox": bbox, "anchor_corridor_pixels": hits}
