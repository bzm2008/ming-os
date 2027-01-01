"""Guard the manual Calamares account and summary transitions in private RAM."""
import hashlib
import os
import re
import secrets
import time

from PIL import Image

from installer_view import name_box, confirmed_name, confirm_entry, page_state
from interaction_gui import move
from update_gui import color, ocr
from update_fixture import require
from chooser import confirm_summary

# First two characters of Install, clear of the pointer in 53131785257.
# The two Next variants are from 53135579717 manual-next and selected-layout-3.
# Use the red channel: the text and both enabled background shades have the
# same red component even when the pointer was over the previous button.
CAPTIONS = {
    "user": {"be4aef985b86b00c7fb9455142911da801e57449276de855715f6215344ad9c5",
             "491e12df2246a3cd8d04a08f8737388f6caffdaae33d9cce62ef76b3f12bca52"},
    "summary": {"1e850c8079a4346e1b362b2872d26a291e6b7051edd3a2cea62f3827fe6a6254"},
}


def private_frame(vm):
    with os.fdopen(os.memfd_create("manual-form", os.MFD_CLOEXEC), "w+b") as buf:
        vm.call("screendump", filename=f"/proc/{os.getpid()}/fd/{buf.fileno()}")
        buf.seek(0)
        with Image.open(buf) as frame:
            require(frame.size == (1280, 800), "unreviewed manual wizard geometry")
            return frame.convert("RGB")


def footer(frame, step):
    state = page_state(frame)
    box = (944, 611, 1046, 656)
    normal = color(frame, box, (8,115,88), 4)
    hover = color(frame, box, (8,102,79), 4)
    (x,y,r,b), count = max((normal, hover), key=lambda item: item[1])
    mask = frame.crop((966,624,1006,646)).getchannel("R").point(lambda v: 255 if v>135 else 0)
    state.update(normal_pixels=normal[1], hover_pixels=hover[1],
                 caption=hashlib.sha256(mask.tobytes()).hexdigest() in CAPTIONS[step],
                 geometry=1900<count<3100 and 78<=r-x<=87 and 28<=b-y<=35)
    if (state["step"] == step and state["action_green"] and not state["action_disabled"]
            and state["geometry"] and not state["caption"]):
        # Translation and keyboard mnemonic variants. Only the isolated
        # footer is read, and a partial or unexpected label must fail.
        pattern = r"(?:下一步(?:[(（]N[)）])?|Next)" if step=="user" else r"(?:安装(?:[(（]I[)）])?|Install)"
        state["caption"] = any(re.fullmatch(pattern,ocr(frame,(x,y,r,b),lang,7,5),re.I)
                               for lang in ("chi_sim+eng","eng"))
    return state


def ready(state, step):
    return (state["step"] == step and state["action_green"] and not state["action_disabled"]
            and state["caption"] and state["geometry"])


def await_action(vm, step):
    # The cursor from the previous click can change both the button's color
    # and the label. Move it clear and require two consecutive positive frames.
    move(vm, 1211, 681)
    previous = False
    for _ in range(35):
        time.sleep(.5)
        frame = private_frame(vm)
        state = vm.report["form"][step] = footer(frame, step)
        require(state["step"] != "install", "unexpected transition before confirmation")
        if ready(state, step):
            if previous:
                return frame
            previous = True
        else:
            previous = False
    raise RuntimeError(f"verified {step} action unavailable")


def personal_fields(vm):
    state = vm.report["form"] = {}
    move(vm, 1211, 681)
    first = private_frame(vm)
    state["initial"] = page_state(first)
    require(state["initial"]["step"] == "user", "unexpected active step before name entry")
    try:
        box = name_box(first)
    except RuntimeError:
        # Only a focus click on the verified user step. No text until the
        # actual full-name focus border has been identified.
        vm.click(399, 114)
        box = name_box(private_frame(vm))
    state["name_focus"] = True
    for attempt in range(2):
        if attempt:
            require(name_box(private_frame(vm)) == box, "name field lost focus")
        vm.key("ctrl+a")
        for c in "mingtester":
            vm.key(c)
        time.sleep(.85)
        frame = private_frame(vm)
        require(name_box(frame) == box, "name focus moved before verification")
        if confirmed_name(frame, box):
            break
    else:
        raise RuntimeError("synthetic name or generated fields not confirmed")
    state["name_and_generated_valid"] = True
    origin = box[0], box[1]+183
    # Same safe QMP alphabet as run.py, with guaranteed letters and digits.
    groups = ("abcdefghjkmnpqrstuvwx", "23456789")
    secret = "".join(secrets.choice(groups[i] if i < 2 else "".join(groups)) for i in range(24))
    for index in (0, 1):
        confirm_entry(vm, origin, index)
        state[f"field_{index}_focused"] = True
        for c in secret:
            vm.key(c)
    confirm_entry(vm, origin, 2)
    state["matched_and_valid"] = True
    await_action(vm, "user")
    vm.click(1009,632)
    return secret


def partition_panel(frame):
    # Calamares 3.3.14 wraps just the partition jobs in a white-margin
    # QLabel below the two previews. Never export unrelated summary sections.
    rows = []
    for y in range(285, 600):
        if all(frame.getpixel((x,y)) == (255,255,255) for x in (363,365,1138,1140)):
            if not rows or y != rows[-1][1]+1:
                rows.append([y,y])
            else:
                rows[-1][1] = y
    panels = [(361, a, 1143, b+1) for a,b in rows if 300 <= a <= 415 and 36 <= b-a <= 265]
    return panels[0] if len(panels) == 1 else None


def review(vm):
    frame = await_action(vm, "summary")
    require(vm.report.get("vda1_mount") == "/boot/efi" and vm.report.get("vda1_format") is False
            and vm.report.get("vda3_mount") == "/" and vm.report.get("vda3_format") is True
            and vm.report["form"].get("matched_and_valid") is True, "lost reviewed manual plan")
    vm.report["summary_screen_confirmed"] = True
    # Keep only the partition section, never the account form or full wizard.
    # The actions panel starts below the two partition diagrams.
    panel = partition_panel(frame)
    vm.report["partition_panel_found"] = panel is not None
    if panel:
        frame.crop(panel).save(vm.out/"manual-summary.png")
    confirm_summary(frame, ocr, panel)
    vm.report["summary_only_explicit_root"] = True
    # The reviewed manual settings.conf has prompt-install: false. Recheck
    # the entire partition section and control immediately before one click.
    current = private_frame(vm)
    require(ready(footer(current,"summary"), "summary") and
            frame.crop((322,70,1144,600)).tobytes() == current.crop((322,70,1144,600)).tobytes(),
            "manual summary changed before confirmation")
    vm.click(1010,632)
