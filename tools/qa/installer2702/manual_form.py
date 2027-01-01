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


# Calamares 3.3.14 UsersPage::labelStatus uses the same StatusOk pixmap
# (state-ok.svg, #27ae60) for every valid nonempty field. Each lives in its
# own horizontal layout. Only the 24 px indicator has a fixed width.
def status_mark(frame, x, y):
    bounds, count = color(frame, (x+187, y-11, 1139, y+37), (39,174,96), 8)
    l,t,r,b = bounds
    valid = (count > 160 and 18 <= r-l <= 25 and 18 <= b-t <= 25 and
             x+193 <= l and abs((t+b)//2-(y+12)) <= 10)
    if valid:
        # The white tick crosses (3,6) and (6,3) of the upstream 8 x 8
        # state-ok.svg. A flat square, warning or error is insufficient.
        icon = frame.crop(bounds).resize((24,24))
        valid = all(min(icon.getpixel(pt)) > 200 for pt in ((9,17),(17,9)))
    return dict(bounds=bounds, pixels=count, valid=valid)


def same_marks(frame, marks):
    if not all(mark["valid"] for mark in marks):
        return False
    # Never recognize an arbitrary patch of green as a shifted validation
    # icon: require the identical real symbol in all three independent rows.
    return len({frame.crop(mark["bounds"]).tobytes() for mark in marks}) == 1


def exact_name(frame, box):
    x,y,r,b = box
    # Test only the fixed synthetic identity. Ignore the blinking cursor by
    # sampling more than once, never by folding different letters together.
    for inset,scale in ((2,4),(3,5)):
        area = (x+inset,y+inset,r-inset,b-inset)
        if ocr(frame,area,"eng",7,scale) == "mingtester":
            return True
        crop = frame.crop(area).convert("L")
        bounds = crop.point(lambda p: 255 if p < 135 else 0).getbbox()
        if bounds:
            glyph = crop.crop(bounds)
            padded = Image.new("L",(glyph.width+18,glyph.height+14),255)
            padded.paste(glyph,(9,7))
            if ocr(padded,(0,0,padded.width,padded.height),"eng",7,scale) == "mingtester":
                return True
    return False


def read_identity(frame, box):
    require(page_state(frame)["step"] == "user" and name_box(frame) == box,
            "name focus moved before verification")
    x,y = box[:2]
    marks = [status_mark(frame,x,y+d) for d in (0,61,122)]
    shared = confirmed_name(frame,box)
    # The shared verifier remains authoritative on the original geometry.
    # For a shifted field use the same pixel minimum, identical 24px badges
    # and exact full-name readback. A missing mark never passes.
    identical = same_marks(frame, marks)
    name_ok = shared or exact_name(frame, box)
    return dict(shared=shared, marks=marks, identical_icons=identical, name_readback=name_ok,
                verified=shared or (identical and name_ok))


def synthetic_sample(vm, frame, box, attempt):
    # Called only before generating a password, while the confirmed first
    # field is focused. Export just this synthetic field and the three narrow
    # validation bands. Never capture login/host values or any lower row.
    x,y,r,b = box
    state = vm.report["form"]
    require(attempt in (1,2) and "name_and_generated_valid" not in state
            and page_state(frame)["step"] == "user" and name_box(frame) == box
            and 315 <= x <= 343 and 86 <= y <= 135 and b-y <= 32 and r-x <= 210,
            "unreviewed pre-credential sample geometry")
    sample = Image.new("RGB", (246, 94), "white")
    sample.paste(frame.crop((x,y,r,b)), (0,0))
    for index, mark in enumerate(state["observations"][-1]["marks"]):
        l,t,right,bottom = mark["bounds"]
        if not mark["valid"]:
            # Narrow status slot only, with the same baseline as the original
            # verifier; exclude adjacent labels, input text and lower rows.
            l,t = x+206, y+61*index
            right,bottom = l+24,t+24
        sample.paste(frame.crop((l,t,right,bottom)), (215, 2+index*31))
    sample.save(vm.out/f"synthetic-name-{attempt}.png")


def enter_identity(vm, box):
    state = vm.report["form"]
    state["observations"] = []
    state["field_box"] = box
    for attempt in (1,2):
        require(name_box(private_frame(vm)) == box, "name field lost focus")
        # The focus within the Qt page can survive even if the top-level
        # window lost keyboard focus. 04 showed the unedited placeholder
        # after both attempts. Activate the verified edit itself first.
        vm.click(box[0]+90,box[1]+12)
        time.sleep(.35)
        require(name_box(private_frame(vm)) == box, "name focus not restored")
        if attempt == 2:
            # Exercise the normal Shift input-language toggle only on this
            # known synthetic field. No credential has been generated yet.
            vm.key("esc")
            require(name_box(private_frame(vm)) == box, "not on the identity entry")
            vm.key("shift")
        vm.key("ctrl+a")
        for c in "mingtester":
            vm.key(c)
            if attempt == 2:
                time.sleep(.15)
        # Like installer_view.field_origin, leave time for validation signals
        # and the caret blink. The second attempt adds inter-key spacing.
        for delay in (.45,.55,.65,.9,.9):
            time.sleep(delay)
            frame = private_frame(vm)
            result = read_identity(frame,box)
            state["observations"].append(dict(attempt=attempt, **result))
            if result["verified"]:
                return
        synthetic_sample(vm, frame, box, attempt)
    raise RuntimeError("synthetic name or generated fields not confirmed")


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
    enter_identity(vm, box)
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
    try:
        confirm_entry(vm, origin, 2)
    except RuntimeError as error:
        if str(error) != "Calamares did not confirm the two entries":
            raise
        # Same status SVG on a resized password row. Never export this frame.
        current = private_frame(vm)
        marks = [status_mark(current,box[0],box[1]+d) for d in (0,61,122,183)]
        require(page_state(current)["step"] == "user" and marks[-1]["bounds"][0] >= box[0]+398
                and same_marks(current, marks), "no matching Calamares password validation marker")
        state["shifted_match_marker"] = True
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
