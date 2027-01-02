"""Read only static greeter marks. No login values, keyboard events or exported pixels."""
import hashlib

from PIL import ImageOps
from update_gui import color, ocr


def card(image):
    """Recognize the enabled, blank card independently of its changing message."""
    if image.size != (1280, 800):
        return None
    # Anchor all bands to the painted login arrow, not absolute Y. Adding
    # the recovery action moves the full card up on a fresh installation.
    bounds, n = color(image, (746, 350, 853, 567), (8, 115, 88), 5)
    x, top, right, bottom = bounds
    if not (850 <= n <= 1250 and 36 <= right-x <= 42 and 36 <= bottom-top <= 42):
        return None
    y = (top+bottom)//2
    if not (410 <= y <= 525 and 750 <= x <= 775):
        return None
    avatar = color(image, (563, y-231, 717, y-130), (14, 97, 86), 9)[1]
    name, ink = color(image, (529, y-130, 751, y-82), (28, 53, 51), 18)
    if not (avatar >= 900 and 131 <= name[2]-name[0] <= 161 and ink >= 550):
        return None
    # Only an empty field paints the gray placeholder across this span.
    box, count = color(image, (523, y-12, 627, y+13), (132, 148, 146), 22)
    if not (84 <= box[2]-box[0] <= 101 and 10 <= box[3]-box[1] <= 21 and count >= 85
            and color(image, (634, y-10, 678, y+10), (255, 255, 255), 3)[1] >= 850):
        return None
    return y


def static_identity(image, y):
    # Compare only the static owner label, never any part of a text field.
    return image.crop((530, y-129, 750, y-82)).tobytes()


def blank(image):
    y = card(image)
    if not y or color(image, (497, y-86, 783, y-44), (163, 49, 45), 35)[1] > 10:
        return None
    return static_identity(image, y)


def rejected(image, before, flags):
    y = card(image)
    if not y:
        return False
    flags["blank_card_returned"] = True
    if static_identity(image, y) != before:
        return False
    flags["same_owner"] = True
    # This region is limited to the .message label in login.css. It cannot
    # overlap the entry or the keyboard. A new welcome or a busy prompt is
    # never a denial. The rejection must be red AND have its exact caption.
    box, amount = color(image, (497, y-86, 783, y-44), (163, 49, 45), 40)
    if not (amount >= 180 and 185 <= box[2]-box[0] <= 235 and 11 <= box[3]-box[1] <= 21
            and abs(box[2]+box[0]-1280) <= 18):
        return False
    flags["red_rejection_band"] = True
    line = image.crop((box[0]-5, box[1]-5, box[2]+5, box[3]+5))
    # Static regression signature only, no text or image in diagnostics.
    glyphs = ImageOps.autocontrast(line.getchannel("G"))
    mask = glyphs.point(lambda v: 255 if v < 136 else 0)
    flags["static_label_sha256"] = hashlib.sha256(mask.tobytes()).hexdigest()
    for source, rect, scale in (
            (line, (0, 0, line.width, line.height), 5),
            (glyphs, (0, 0, 5+64+1, glyphs.height), 6),
            (glyphs, (0, 0, glyphs.width, glyphs.height), 3)):
        if "验证失败" in ocr(source, rect, "chi_sim", 7, scale):
            flags["exact_denial"] = True
            return True
    return False


def action(image, label, diagnostic=None):
    """Locate only the centered ink of the specified static recovery button."""
    if image.size != (1280, 800) or label not in ("忘记密码", "重启并恢复"):
        return None
    if label == "忘记密码":
        y = card(image)
        if y is None:
            return None
        start, stop = y+79, y+142
    else:
        if card(image) is not None:
            return None
        start, stop = 340, 600
    # Button labels are #087358. The message, input and owner text use
    # different colors. The reboot dialog also has a shorter back button.
    from code_rows import runs
    from PIL import Image, ImageChops
    strip = image.crop((567, start, 713, stop)).convert("RGB")
    r, g, b = ImageChops.difference(strip, Image.new("RGB", strip.size, (8, 115, 88))).split()
    ink = ImageChops.lighter(r, ImageChops.lighter(g, b)).point(lambda i: 255 if i < 56 else 0)
    candidates = []
    for a, end in runs(ink.getprojection()[1]):
        if not 11 <= end - a <= 20:
            continue
        left, _, right, _ = ink.crop((0, a, strip.width, end)).getbbox()
        if abs(left+right-strip.width) > 7 or abs(right-left-15*len(label)) > 6:
            continue
        candidates.append((left, a, right, end))
    if diagnostic is not None:
        diagnostic["unique_ink"] = len(candidates) == 1
    if len(candidates) != 1:
        return None
    x, t, right, bottom = candidates[0]
    line = ImageOps.autocontrast(strip.crop((x-5, t-5, right+5, bottom+5)).getchannel("R"))
    if diagnostic is not None:
        mask = line.point(lambda v: 255 if v < 136 else 0)
        diagnostic["static_label_sha256"] = hashlib.sha256(mask.tobytes()).hexdigest()
    for scale in (5, 3, 7):
        if ocr(line, (0, 0, *line.size), "chi_sim", 7, scale) == label:
            return 567 + (x+right)//2, start + (t+bottom)//2
