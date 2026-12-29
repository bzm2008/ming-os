"""Inspect antialiased X11 pixels by subtracting the same scene with text hidden."""
from collections import Counter

from PIL import Image, ImageChops


def inside(outer, inner, tolerance=0):
    x, y, w, h = outer
    a, b, c, d = inner
    return (c > 0 and d > 0 and x - tolerance <= a and y - tolerance <= b and
            a + c <= x + w + tolerance and b + d <= y + h + tolerance)


def infer_offset(registrations):
    """Offline only. Require a strict majority for each axis and at most 1px AA rounding."""
    axes = [Counter(), Counter()]
    for predicted, actual in registrations:
        for axis, values in enumerate(axes):
            delta = actual[axis] - predicted[axis]
            values.update((delta, delta + actual[axis + 2] - predicted[axis + 2]))
    result = []
    for axis in axes:
        if not axis:
            raise ValueError("no window registration data")
        shift, count = axis.most_common(1)[0]
        if abs(shift) > 8 or 2 * count <= sum(axis.values()) or any(abs(i - shift) > 1 for i in axis):
            raise ValueError("inconsistent or ambiguous window registration")
        result.append(shift)
    return result


def raster_bounds(page, background, area):
    x, y, w, h = area
    box = (x, y, x + w, y + h)
    delta = ImageChops.difference(page.crop(box), background.crop(box)).convert("L")
    bounds = delta.point(lambda level: 255 if level >= 12 else 0).getbbox()
    if not bounds:
        raise ValueError("no visible label pixels")
    a, b, c, d = bounds
    return [x + a, y + b, c - a, d - b]


def ink_samples(page, background, cell):
    """Cell is xywh in the actual screen. Keep row projections to inspect thin strokes."""
    x, y, w, h = cell
    box = (x, y, x + w, y + h)
    delta = ImageChops.difference(page.crop(box), background.crop(box)).convert("L")
    histogram = delta.histogram()
    return {"bounds": delta.getbbox(), "pixels": sum(histogram[12:]),
            "strong_pixels": sum(histogram[128:]), "peak_delta": delta.getextrema()[1],
            "row_peak_delta": [delta.crop((0, i, w, i + 1)).getextrema()[1] for i in range(h)]}


def save_zoom(page, area, destination):
    x, y, w, h = area
    crop = page.crop((x, y, x + w, y + h))
    crop.resize((w * 8, h * 8), Image.Resampling.NEAREST).save(destination)


def violations(row, viewport):
    results = []
    if not row["mapped"] or not inside(viewport, row["allocation"], 1):
        results.append("out of viewport")
    if not inside(row["allocation"], row["ink"], 1):
        results.append("Pango ink outside allocation")
    if not (inside(row["raster"], row["ink"], 1) and inside(row["ink"], row["raster"], 1)):
        results.append("rendered text does not align with Pango ink")
    if row["ellipsized"] or row["unknown"] or not row["runs"]:
        results.append("ellipsized, missing or unresolved glyph")
    if any("Noto Sans CJK SC" not in run["family"] for run in row["runs"]):
        results.append("unexpected CJK fallback")
    if any(not 0 < value < row["allocation"][3] for value in row["baselines"]):
        results.append("invalid baseline")
    for glyph in row["cells"]:
        if glyph["pixels"] < 5 or glyph["peak_delta"] < 40:
            results.append("no usable image for " + glyph["char"])
    return results
