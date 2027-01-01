"""Recognize the actual Qt popup, then recheck the dialog and the pending mount table."""
import hashlib
import re
import time

from PIL import Image, ImageChops

# 53000975253, manually reviewed existing-root-editor-1.png. Fixed at 1280x800.
# Never send OK if the reviewed dialog controls have moved.
ANCHORS = {
    (363, 228, 431, 248): "23d4ffde4cc83d266f2dbc1fd5d07fec21798e0056d03fbe76f7c0748b798639",
    (468, 112, 515, 163): "fe84f301f8af72d93ee357e05225f2cb5397db6d74699a2283367847a50509a0",
    (448, 171, 658, 187): "d3c587c8f29d636f91519e8ecc3eed26eba9f87a7611450c0f26989f6c7e1192",
    (767, 655, 811, 675): "426d53fd172f3fc0d127921763313940bb37c8cfc5620ed6abde1a7baa698080",
}
BOOT = ((452, 352, 468, 366), "b2ee8ff4b7e9d613e483573043d3a6cff7c54d937f38baf42321daf99d5dc7ad")


def check(value, reason):
    if not value:
        raise RuntimeError(reason)


def mask(frame, box):
    return hashlib.sha256(frame.crop(box).convert("L").point(lambda x: 0 if x < 100 else 255).tobytes()).hexdigest()


def controls(frame, part, formatting):
    check(frame.size == (1280, 800) and part in (1, 3) and (part == 3 or not formatting),
          "unsupported editor target")
    check(all(mask(frame, box) == digest for box, digest in ANCHORS.items()), "editor control mismatch")
    if part == 1:
        check(mask(frame, BOOT[0]) == BOOT[1], "ESP boot flag not confirmed")
    for y, selected in ((122, not formatting), (152, formatting)):
        field = frame.crop((453, y-3, 459, y+3)).convert("L")
        count = sum(pixel < 125 for pixel in field.getdata())
        check(count >= 20 if selected else count == 0, "unexpected keep or format state")


def ink(frame, box):
    # Detect either dark-on-white or highlighted white-on-blue text. Use the
    # empty right margin in the same row, not a hardcoded highlight colour.
    crop = frame.crop(box).convert("L")
    ref = crop.crop((crop.width - 1, 0, crop.width, crop.height)).resize(crop.size, Image.Resampling.NEAREST)
    return ImageChops.difference(crop, ref).point(lambda x: 255 if x > 78 else 0)


def slash(glyph):
    if not glyph.getbbox():
        return False
    g = glyph.crop(glyph.getbbox())
    top, bottom = g.crop((0, 0, g.width, 3)).getbbox(), g.crop((0, g.height-3, g.width, g.height)).getbbox()
    return (3 <= g.width <= 8 and 8 <= g.height <= 16 and top is not None and bottom is not None
            and top[0] > bottom[0] and top[2] > bottom[2])


def path_label(glyph, path, read):
    box = glyph.getbbox()
    if not box or (path == "/" and not slash(glyph)):
        return False
    if path == "/":
        return True
    if path != "/boot/efi" or not 40 <= box[2]-box[0] <= 68:
        return False
    # Do not normalize ambiguous paths or accept a substring. A single OCR
    # error such as /bt/efi, or a clipped /boot/e..., must never pass.
    patch = glyph.crop(box)
    page = Image.new("L", (patch.width+16, patch.height+12), 255)
    page.paste(ImageChops.invert(patch), (8, 6))
    return any(read(page, (0, 0, page.width, page.height), "eng", psm, scale) == path
               for psm, scale in ((7, 4), (8, 3), (7, 6), (13, 5)))


def popup(frame, read):
    # Debian Calamares 3.3.14 PartitionDialogHelpers.cpp sorts eight choices
    # under UEFI. Position alone is insufficient: validate both target labels.
    glyphs = ink(frame, (451, 252, 581, 510))
    lines = []
    for y in range(glyphs.height):
        if glyphs.crop((0, y, glyphs.width, y+1)).getbbox():
            if not lines or y > lines[-1][1]+1:
                lines.append([y,y])
            else:
                lines[-1][1] = y
    rows = [(a,b) for a,b in lines if 8 <= b-a+1 <= 16]
    check(len(rows) >= 8, "eight visible mount choices not observed")
    rows = rows[:8]
    centers = [(a+b)//2 for a,b in rows]
    step = (centers[-1] - centers[0]) / 7
    check(centers[0] <= 22 and 13 <= step <= 31 and
          all(abs(c - centers[0] - i*step) <= 2 for i,c in enumerate(centers)), "unstable popup geometry")
    items = [glyphs.crop((0,a,130,b+1)) for a,b in rows]
    check(path_label(items[0], "/", read) and path_label(items[2], "/boot/efi", read),
          "popup root or ESP label unavailable")
    return {3: (510, 252 + centers[0]), 1: (510, 252 + centers[2])}


def assign_mount(vm, part, editor):
    from manual import image, ocr
    check(part in (1,3) and (part == 1 or vm.report.get("vda1_mount") == "/boot/efi"),
          "unexpected mount sequence")
    path = {1: "/boot/efi", 3: "/"}[part]
    editor(vm,part)
    controls(image(vm,f"existing-root-editor-{part}"), part, False)
    if part == 3:
        vm.click(456,152)
        time.sleep(.45)
        controls(image(vm,"target-format-warning"), part, True)
    vm.click(902,239)
    time.sleep(.45)
    choices = popup(image(vm,f"mount-options-{part}"), ocr)
    vm.click(*choices[part])
    # Move focus off the editable combo so no caret obscures the readback.
    vm.click(508,90)
    selected = image(vm, "esp-keep" if part == 1 else "root-format")
    controls(selected, part, part == 3)
    check(path_label(ink(selected,(451,229,560,249)),path,ocr), "unexpected selected mount")
    vm.click(789,665)
    time.sleep(.6)
    table = image(vm, f"selected-layout-{part}")
    # The name column stretches; the last column is right-anchored. Confirm
    # the real mount cells again before moving away from partition editing.
    for n in ((1,) if part == 1 else (1,3)):
        y = 225 if n == 1 else 265
        expected = "/boot/efi" if n == 1 else "/"
        check(path_label(ink(table,(1011,y-8,1072,y+9)),expected,ocr),
              f"pending mount is not visible for vda{n}")
    vm.report[f"vda{part}_mount"] = path
    vm.report[f"vda{part}_format"] = part == 3


def safe_summary(readings):
    bad = r"抹除磁盘|清空磁盘|删除分区|移除分区|调整分区|Erasedisk|Deletepartition|Resizepartition|/dev/(?:vd[b-z]|sd|nvme|vda[02456789]|vda[13][0-9])"
    if any(re.search(bad, text, re.I) for text in readings):
        return False
    for text in readings:
        lines = [line for line in text.splitlines() if re.search(r"格式化|Format",line,re.I)]
        if lines and (len(lines) != 1 or "/dev/vda1" in lines[0]):
            return False
    return any(re.search(r"(?:格式化|Format)[^\n]{0,60}/dev/vda3(?!\d)|/dev/vda3(?!\d)[^\n]{0,60}(?:格式化|Format)",
                         text,re.I) for text in readings)


def confirm_summary(im, read):
    # Keep line breaks so formatting a different partition cannot be inferred
    # safe merely because /dev/vda3 also appears in the same screenshot.
    import csv
    import io
    readings = []
    for psm in (6,11):
        raw = read(im,(320,70,1145,605),"chi_sim+eng",psm,3,True)
        lines = {}
        for row in csv.DictReader(io.StringIO(raw), delimiter="\t", quoting=csv.QUOTE_NONE):
            if row.get("text"):
                lines.setdefault(tuple(row[k] for k in ("block_num","par_num","line_num")),[]).append(row["text"])
        readings.append("\n".join("".join(line).replace(" ","") for line in lines.values()))
    check(safe_summary(readings), "manual summary does not bind formatting exclusively to /dev/vda3")
