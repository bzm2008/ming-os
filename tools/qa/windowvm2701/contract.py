"""Fixed identities, output schemas and measurement helpers for disposable VM motion."""
import math
import re
from pathlib import Path
import statistics

BASE = ('52780378400', 'aea70b2b6331f1e987dbbbea2c61446636e960e2',
        '174185e33d284719b9a2bc6b987758f1a06419c4bee7518f564769b6436a9da4', 1860247552)
ROOT = Path('/usr/local/lib/ming-qa-window2701')
HOME = Path('/home/mingtester')
OUT = HOME / '.cache/ming-qa-window2701'
SIZE = (1280, 800)
ROI = (128, 100, 960, 712)
BODY = (220, 46, 153)
ICON = (13, 251, 5)
MODES = ('default', 'disabled')
KINDS = ('open', 'minimize', 'restore', 'close')
# Exact paths, no arbitrary overlay manifest destinations.
OVERLAY = {'ming-wm': '/usr/bin/ming-wm', **{name + '.py': '/usr/lib/ming-os/ming_shell/' + name + '.py'
                                          for name in ('dock', 'dock_model', 'taskbar27', 'x11')}}
CYCLES = {'default': 8, 'disabled': 5}


def check(condition, label='window VM check failed'):
    if not condition:
        raise RuntimeError(label)


def pin(text):
    if text == 'overlay\n' or re.fullmatch(r'overlay [0-9]{2}\n', text):
        return {'baseline': BASE, 'overlay': BASE}
    match = re.fullmatch(r'native ([1-9][0-9]{5,15}) ([a-f0-9]{40}) ([a-f0-9]{64}) ([1-9][0-9]{8,9})\n', text)
    check(match and match[2] != BASE[1] and match[3] != BASE[2], 'invalid request')
    return {'baseline': BASE, 'native': (*match.groups()[:3], int(match[4]))}


def quantiles(values):
    check(values and all(type(v) in (float, int) and math.isfinite(v) and v >= 0 for v in values))
    sorted_values = sorted(values)
    return {'p50': statistics.median(sorted_values), 'p95': sorted_values[math.ceil(.95 * len(values)) - 1],
            'max': max(sorted_values)}


def mask(image, color, tolerance=6):
    from PIL import ImageChops
    channels = [plane.point([255 if abs(i - value) <= tolerance else 0 for i in range(256)])
                for plane, value in zip(image.convert('RGB').split(), color)]
    return ImageChops.darker(ImageChops.darker(channels[0], channels[1]), channels[2])


def occupancy(image, color=BODY, tolerance=6):
    selected = mask(image, color, tolerance)
    return {'pixels': selected.histogram()[255], 'bbox': selected.getbbox()}


def changed_pixels(a, b, tolerance=8):
    from PIL import ImageChops
    channels = ImageChops.difference(a, b).split()
    largest = ImageChops.lighter(ImageChops.lighter(channels[0], channels[1]), channels[2])
    hist = largest.histogram()
    return sum(hist[tolerance+1:])


def summarize(rows):
    result = {}
    for mode in MODES:
        result[mode] = {}
        for kind in KINDS:
            matching = [row for row in rows if row['mode'] == mode and row['kind'] == kind]
            check(len(matching) == CYCLES[mode], 'incomplete motion samples')
            result[mode][kind] = {field: quantiles([r[field] for r in matching])
                                  for field in ('settled_ms', 'key_ms', 'intermediate_frames', 'sample_count')}
    return result
