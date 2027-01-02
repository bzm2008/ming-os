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


# Reviewed original QMP mount-options-1.png, run 53131785257. These are
# foreground-only masks, not OCR guesses. The first popup item has a pale
# hover background, hence the two slash variants. The plain slash also
# appears in the first column of the real unselected/selected table rows.
ROOT_MASKS = {
    ((4, 11), "3ddcb80b728a88cec4c7bab25f9f1180ab5ca344a990f8ac804e0e034a67472d"),
    ((5, 12), "ea1a57be1c41601f717b1c588f7b6bf4dd9c6ba6040099c186be7573a30c310f"),
}
BOOT_MASK = ((31, 12), "58b3a3cf2691b99d75f395a2bc50850c76c3331182e863c4746380a563a393c5")
ESP_MASK = ((48, 12), "f7477c57ff03c042b32d53b047079552d271ec38378b78560e14c7a258ade4c1")


def ink(frame, box):
    # Qt draws white on blue when selected and black on white otherwise.
    # Use a row-local background sample. The red channel has high contrast
    # in both states. Thresholds calibrated on the same /dev/vda1 row in
    # manual-edit-1.png and manual-target-1.png produce identical masks.
    crop = frame.crop(box).convert("RGB").getchannel("R")
    ref = crop.crop((crop.width - 1, 0, crop.width, crop.height)).resize(crop.size, Image.Resampling.NEAREST)
    dark = ImageChops.subtract(ref, crop).point(lambda v: 255 if v > 78 else 0)
    light = ImageChops.subtract(crop, ref).point(lambda v: 255 if v > 106 else 0)
    return ImageChops.lighter(dark, light)


def signature(glyph):
    box = glyph.getbbox()
    if not box:
        return None
    label = glyph.crop(box)
    return label.size, hashlib.sha256(label.tobytes()).hexdigest()


def path_label(glyph, path):
    observed = signature(glyph)
    return ((path == "/" and observed in ROOT_MASKS)
            or (path == "/boot/efi" and observed == ESP_MASK))


def mount_cell(table, y):
    # QHeaderView::ResizeToContents expands the mount column as soon as
    # /boot/efi is assigned. Do not include the previous column's volume
    # label (e.g. ROOTQA2702) when checking a narrow single slash.
    borders = [x for x in range(980, 1100)
               if all(190 < table.getpixel((x, line))[0] < 214 for line in range(196, 213))]
    check(len(borders) == 2 and borders[1] == 1074 and 40 <= borders[1]-borders[0] <= 85,
          "mount column boundaries not identified")
    return ink(table, (borders[0]+1, y-8, borders[1], y+9))


def popup(frame):
    check(frame.size == (1280, 800), "unreviewed display geometry")
    # Debian Calamares 3.3.14 PartitionDialogHelpers.cpp sorts eight choices
    # under UEFI. Position alone is insufficient: validate both target labels.
    glyphs = ink(frame, (451, 252, 890, 396))
    lines = []
    for y in range(glyphs.height):
        if glyphs.crop((0, y, glyphs.width, y+1)).getbbox():
            if not lines or y > lines[-1][1]+1:
                lines.append([y,y])
            else:
                lines[-1][1] = y
    rows = [(a,b) for a,b in lines if 8 <= b-a+1 <= 16]
    check(len(rows) == 8, "eight visible mount choices not observed")
    centers = [(a+b)//2 for a,b in rows]
    step = (centers[-1] - centers[0]) / 7
    check(centers[0] <= 22 and 13 <= step <= 31 and
          all(abs(c - centers[0] - i*step) <= 2 for i,c in enumerate(centers)), "unstable popup geometry")
    items = [glyphs.crop((0,a,glyphs.width,b+1)) for a,b in rows]
    check(path_label(items[0], "/"), "root choice did not match reviewed popup")
    check(signature(items[1]) == BOOT_MASK, "expected /boot between root and ESP")
    check(path_label(items[2], "/boot/efi"), "ESP choice did not match reviewed popup")
    return {3: (510, 252 + centers[0]), 1: (510, 252 + centers[2])}


# Empty editable mount selector only. Bound to reviewed QMP images from
# runs 53135579717 and 53145620305, for both FAT and ext4 editors.
def empty_mount(frame, part):
    controls(frame, part, part == 3)
    region = frame.crop((454,230,875,248)).convert("RGB")
    check(hashlib.sha256(region.tobytes()).hexdigest() ==
          "2148779d8b5dd6f3e0493041ae9d68a64204b14d09a1d2cb657a1ea9ed4bec94",
          "not the empty mount editor")


def assign_mount(vm, part, editor):
    from manual import image
    from interaction_gui import move
    check(part in (1,3) and (part == 1 or vm.report.get("vda1_mount") == "/boot/efi"),
          "unexpected mount sequence")
    path = {1: "/boot/efi", 3: "/"}[part]
    editor(vm,part)
    move(vm,824,179)
    time.sleep(.35)
    before = image(vm,f"existing-root-editor-{part}")
    vm.report[f"vda{part}_anchors"] = [mask(before,rect)==value for rect,value in ANCHORS.items()]
    controls(before, part, False)
    if part == 3:
        vm.click(456,152)
        time.sleep(.45)
        controls(image(vm,"target-format-warning"), part, True)
    vm.click(902,239)
    time.sleep(.45)
    menu = image(vm,f"mount-options-{part}")
    if getattr(vm,"observe_focus",None):
        vm.report[f"vda{part}_combo"] = vm.observe_focus()
    try:
        choices = popup(menu)
    except RuntimeError:
        # Only if the full dialog and exact empty field are still visible.
        # Never accept a partial or ambiguous menu as a verified path.
        empty_mount(menu, part)
        vm.click(705,239)
        time.sleep(.4)
        move(vm,824,179)
        current = image(vm,f"edit-focus-{part}")
        controls(current, part, part == 3)
        check(any(sum(current.getpixel((x,y))[2] > current.getpixel((x,y))[0]+40
                      for x in range(460,875)) > 320 for y in range(224,231)),
              "editable mount field lacks focus")
        if getattr(vm,"observe_focus",None):
            vm.report[f"vda{part}_entry"] = vm.observe_focus()
            check(vm.report[f"vda{part}_entry"]["focus"] in ("installer","same_process"), "no keyboard focus")
        # Test the native editable control, without an Enter or automatic
        # path correction. Full readback below is still mandatory before OK.
        for char in path:
            vm.key("slash" if char == "/" else char)
            time.sleep(.12)
        vm.report[f"vda{part}_selection"]="typed"
    else:
        vm.report[f"vda{part}_popup"] = dict(review_run=53131785257, labels=["/", "/boot", "/boot/efi"],
                                            selected_point=choices[part])
        vm.report[f"vda{part}_selection"]="menu"
        vm.click(*choices[part])
    # Move focus off the editable combo so no caret obscures the readback.
    vm.click(508,90)
    selected = image(vm, "esp-keep" if part == 1 else "root-format")
    controls(selected, part, part == 3)
    # Check the full editable field. Extra text beyond the known path is unsafe.
    check(path_label(ink(selected,(451,229,890,249)),path), "unexpected selected mount")
    vm.click(789,665)
    time.sleep(.6)
    table = image(vm, f"selected-layout-{part}")
    # Require both untouched old volumes to remain unassigned as well.
    expected = {1: "/boot/efi"}
    if part == 3:
        expected[3] = "/"
    for n in (1, 2, 3, 4):
        cell = mount_cell(table, 205 + n*20)
        check(path_label(cell, expected[n]) if n in expected else not cell.getbbox(),
              f"unexpected pending mount for vda{n}")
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


def confirm_summary(im, read, panel=None):
    # Keep line breaks so formatting a different partition cannot be inferred
    # safe merely because /dev/vda3 also appears in the same screenshot.
    import csv
    import io
    readings = []
    passes = [((320,70,1145,605), 6, 3), ((320,70,1145,605), 11, 3)]
    if panel:
        passes.extend([(panel,6,3), (panel,6,5)])
    for region, psm, scale in passes:
        raw = read(im,region,"chi_sim+eng",psm,scale,True)
        lines = {}
        for row in csv.DictReader(io.StringIO(raw), delimiter="\t", quoting=csv.QUOTE_NONE):
            if row.get("text"):
                lines.setdefault(tuple(row[k] for k in ("block_num","par_num","line_num")),[]).append(row["text"])
        readings.append("\n".join("".join(line).replace(" ","") for line in lines.values()))
    check(safe_summary(readings), "manual summary does not bind formatting exclusively to /dev/vda3")
