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


def shade(image):
    if (empty_lock(image) or color(image, (25, 19, 74, 66), (130, 215, 212), 4)[1] < 100
            or color(image, (396, 110, 884, 244), (19, 60, 56))[1] <= 4100):
        return False
    # Check both actual hint lines. Do not infer an unlocked shade merely
    # from a missing entry field or a session flag.
    hints = image.crop((492, 695, 788, 760)).convert("L").point(lambda v: 0 if v > 155 else 255)
    for scale in (3, 5):
        top = ocr(hints, (0, 0, 296, 31), "chi_sim", 7, scale)
        bottom = ocr(hints, (0, 31, 296, 65), "chi_sim", 7, scale)
        if "仅遮屏" in top and "未启用密码保护" in top and "空格" in bottom and "继续" in bottom:
            return True
    return False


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
    sample = {"passed": False, "stage": "power-menu"}
    vm.report["lock_observations"][mode] = sample
    vm.save("lock-" + mode)
    try:
        plan = layout(vm)
        vm.click(*plan.start)
        wait_text(vm, lambda t: bool(re.search("常用应用|最近使用|全部应用", t)), 15, (0, 0, *vm.size))
        vm.click(*plan.power)
        vm.click(*observe(vm, lock_tile, 15))
        if secret is None:
            sample["stage"] = "shade-warning"
            observe(vm, shade, 20)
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
