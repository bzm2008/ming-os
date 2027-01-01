"""In-memory recognition for the one-time 2 × 5 × 4 synthetic enrollment card only."""
import io
import re
import subprocess


def runs(values):
    start = None
    for index, value in enumerate([*values, False]):
        if value and start is None:
            start = index
        elif not value and start is not None:
            yield start, index
            start = None


def boxes(gray):
    # 22px monospace, four spaces and twenty digits. Discard other labels,
    # buttons, headings, single lines, clipped rows and ambiguous layouts.
    for threshold in (148, 110, 174):
        ink = gray.point([255 if v < threshold else 0 for v in range(256)])
        _, horizontal = ink.getprojection()
        lines = []
        for y, bottom in runs(horizontal):
            if not 12 <= bottom-y <= 23:
                continue
            band = ink.crop((0, y, ink.width, bottom))
            spans = list(runs(band.getprojection()[0]))
            if len(spans) != 20 or not all(4 <= r-l <= 17 for l, r in spans):
                continue
            centers = [(l+r)/2 for l, r in spans]
            if not all((20 <= gap <= 38 if i % 4 == 0 else 10 <= gap <= 18)
                       for i, gap in enumerate((b-a for a, b in zip(centers, centers[1:])), 1)):
                continue
            left, right = spans[0][0], spans[-1][1]
            if left >= 5 and right + 5 <= ink.width:
                lines.append((left, y, right, bottom))
        if (len(lines) == 2 and abs(lines[0][0]-lines[1][0]) < 4
                and 21 <= lines[1][1]-lines[0][1] <= 52):
            return lines
    return []


def read_lines(gray, lines):
    from PIL import ImageOps
    output = []
    for box in lines:
        crop = ImageOps.autocontrast(gray.crop(box))
        padded = ImageOps.expand(crop, border=8, fill=255)
        stream = io.BytesIO()
        padded.resize((padded.width*4, padded.height*4)).save(stream, format="PNG")
        # No input file, text log, subprocess argument or exception message
        # includes the digits. Never guess a missing or ambiguous character.
        result = subprocess.check_output(
            ["tesseract", "stdin", "stdout", "-l", "eng", "--psm", "7",
             "-c", "tessedit_char_whitelist=0123456789"],
            input=stream.getvalue(), stderr=subprocess.DEVNULL, timeout=8)
        digits = b"".join(result.split())
        if not re.fullmatch(rb"[0-9]{20}", digits):
            return None
        output.append(digits.decode("ascii"))
    return "".join(output) if len(output) == 2 else None


def read(image):
    gray = image.crop((335, 128, 945, 670)).convert("L")
    return read_lines(gray, boxes(gray))
