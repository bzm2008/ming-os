"""Optional observations on the existing BIOS guest. No files, recordings or key transcripts."""
import hashlib
import re
import secrets
import time

from coordinates import layout, power_tiles
from initial_owner import typed
from interaction_gui import empty_lock
from owner_probe import frame
from update_gui import color, ocr


def lock_tile(image):
    tiles = power_tiles(image)
    if "lock" in tiles and "logout" not in tiles:
        x, y = tiles["lock"]
        if color(image, (x-24, y-26, x+24, y+26), (49, 128, 111), 4)[1] > 40:
            return x, y


def shade(image, sample):
    # The regular chevron test overlaps the warning at y=702..726. Check
    # both full text bands (authlab_session.inspect), not the central 28px.
    if image.size != (1280, 800):
        return False
    mark = color(image, (25, 19, 74, 66), (130, 215, 212), 4)[1] > 100
    clock = color(image, (396, 110, 884, 244), (19, 60, 56))[1] > 4100
    sample.update(mark=mark, clock=clock, geometry=list(image.size))
    if not mark or not clock:
        return False
    sample.update(ordinary_prompt=ordinary_prompt(image), old_empty_gate=empty_lock(image))
    if sample["ordinary_prompt"]:
        return False
    # Neither a single-line prompt, an entry nor an error may qualify.
    def band(rect):
        crop = image.crop(rect)
        pixels = crop.load()
        counts = [sum(min(pixels[x, y]) > 200 for y in range(crop.height)) for x in range(crop.width)]
        ink = [i for i, value in enumerate(counts) if value]
        if not ink:
            return False, 0
        return (168 <= ink[-1]-ink[0]+1 <= 239 and abs(ink[0]+ink[-1]-crop.width) < 8
                and max(counts) <= 22 and all(any(counts[x:x+40]) for x in (45, 104, 174))), sum(counts)
    upper, top = band((505, 696, 775, 722))
    lower, bottom = band((505, 729, 775, 755))
    sample.update(warning_band=upper, wake_band=lower, upper_white=top, lower_white=bottom)
    if not upper or not lower or not (240 < top < 2400 and 130 < bottom < 2200):
        return False
    # Only two tightly bounded, non-input labels. Keep OCR agreement
    # separate from the renderer's mutually exclusive two-line state.
    hints = image.crop((492, 695, 788, 760)).convert("L")
    probe = hints.point(lambda v: 0 if v > 155 else 255)
    if "ocr_warning" not in sample:
        title = ocr(probe, (0, 0, 296, 31), "chi_sim", 7, 5)
        note = ocr(probe, (0, 31, 296, 65), "chi_sim", 7, 5)
        sample.update(ocr_warning="仅遮屏" in title and "未启用密码保护" in title,
                      ocr_wake="空格" in note and "继续" in note)
    return hashlib.sha256(hints.tobytes()).digest()


def ordinary_prompt(image):
    if image.size != (1280, 800) or not empty_lock(image):
        return False
    # Both BIOS and UEFI in 53140444507 (four blank states) have this
    # precise ordinary password hint. No F8, scan, error or shade hint.
    hint = image.crop((425, 729, 855, 757)).convert("RGB")
    return hashlib.sha256(hint.tobytes()).hexdigest() == (
        "595b2386311b1e2d9302d2258564e23a7de466de2315c13b5430bd96356956f7")


def one_mask(image):
    # lock-visual.c: 1280x800, scale 8/9, pitch 11.56px, first dot
    # centered at (647.11,688.64). Reject empty fields, errors and two dots.
    if image.size != (1280, 800):
        return False
    box, count = color(image, (548, 673, 754, 704), (15, 82, 72), 25)
    return (14 <= count <= 36 and 643 <= box[0] <= 646 and 685 <= box[1] <= 687
            and 649 <= box[2] <= 651 and 690 <= box[3] <= 693
            and color(image, (548, 673, 754, 704), (236, 248, 244), 10)[1] > 6240
            and color(image, (25, 19, 74, 66), (130, 215, 212), 4)[1] > 100)


def measure(vm, sample):
    # No OCR, artificial dwell, vm.key's 150ms sleep or disk I/O between
    # verifying two consecutive empty lock frames and submitting the key.
    sample.update(stage="password-only-hint", samples=0, lower_ms=0, upper_ms=None)
    event = [{"type": "qcode", "data": secrets.choice("abcdefghjkmnpqrstuvwx")}]
    deadline = time.monotonic() + 20
    seen = 0
    while time.monotonic() < deadline:
        seen = seen + 1 if ordinary_prompt(frame(vm)) else 0
        if seen == 2:
            break
        time.sleep(.016)
    else:
        raise TimeoutError("password-only prompt")
    sample["stage"] = "first-mask"
    start = time.monotonic_ns()
    vm.call("send-key", keys=event, **{"hold-time": 45})
    while time.monotonic_ns() - start < 2_000_000_000 and sample["samples"] < 120:
        before = time.monotonic_ns()
        image = frame(vm)
        after = time.monotonic_ns()
        sample["samples"] += 1
        if one_mask(image):
            sample["upper_ms"] = (after-start+999)//1000 / 1000
            return
        if ordinary_prompt(image):
            sample["lower_ms"] = (before-start)//1000 / 1000
    raise TimeoutError("mask not observed")


def exercise(vm, observe, wait_text, return_screen, secret=None):
    mode = "shade" if secret is None else "password"
    sample = vm.report["lock_observations"][mode]
    sample.update(stage="power-menu")
    vm.save("lock-" + mode)
    try:
        plan = layout(vm)
        vm.click(*plan.start)
        wait_text(vm, lambda t: bool(re.search("常用应用|最近使用|全部应用", t)), 15, (0, 0, *vm.size))
        vm.click(*plan.power)
        vm.click(*observe(vm, lock_tile, 15))
        if secret is None:
            sample["stage"] = "shade-warning"
            observe(vm, lambda image: shade(image, sample), 20)
            sample.update(warning_visible=True, stage="shade-wake")
            vm.key("spc")
        else:
            measure(vm, sample)
            sample["stage"] = "cancel-input"
            observe(vm, one_mask, 4)
            vm.key("esc")
            observe(vm, ordinary_prompt, 6)
            sample.update(cleared=True, stage="pam-unlock")
            typed(vm, secret)
        return_screen()
        sample.update(returned=True, stage="document-readback")
    finally:
        vm.save("lock-" + mode)


def shutdown(vm, observe, wait_text):
    # Same GUI power dispatch as run.normal_power, but anonymous frame
    # reads only. Called only after the expected desktop has returned.
    import json
    from run import finish_power_monitor
    plan = layout(vm)
    vm.click(*plan.start)
    wait_text(vm, lambda t: bool(re.search("常用应用|最近使用|全部应用", t)), 15, (0, 0, *vm.size))
    vm.click(*plan.power)
    vm.click(*observe(vm, lambda image: power_tiles(image).get("shutdown"), 15))
    wait_text(vm, lambda t: "关机" in t and bool(re.search("确定|确认|将关闭|未保存|即将", t)), 15)

    def confirm(image):
        ys = [y for y in range(410, 528) if all(abs(a-b) <= 5 for a, b in
              zip(image.getpixel((619, y)), (8, 115, 88)))]
        if 30 <= len(ys) <= 62 and ys[-1]-ys[0] <= 63:
            return 640, ys[len(ys)//2]

    vm.click(*observe(vm, confirm, 8))
    vm.proc.wait(timeout=45)
    events = list(vm.terminal_events)
    for line in vm.stream:
        event = json.loads(line)
        if event.get("event") in ("RESET", "SHUTDOWN"):
            events.append(event)
    finish_power_monitor(vm, "shutdown", events)
