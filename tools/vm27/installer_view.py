"""Closed-loop mode selection for the empty 48 GiB disk in the installer lab."""
import hashlib
import json
import re
from pathlib import Path
import time

from PIL import Image
from coordinates import box
from update_fixture import require
from update_gui import color,ocr


def location(im):
    require(im.size==(1280,800),'unknown guest display')
    # Adwaita can blend the disabled color with the white card. Accept
    # the two measured paint variants only at the expected button region.
    candidates=[]
    for shade in ((233,242,239),(212,229,223)):
        bounds,n=color(im,(879,564,1130,666),shade,tolerance=2)
        left,top,right,bottom=bounds
        if 3800<n<7050 and 144<=right-left<=157 and 41<=bottom-top<=48:
            candidates.append((right-911,bottom-570))
    require(len(candidates)==1,'disabled primary action not located')
    x,y=candidates[0]
    # The native window may be centered just before or just after the
    # bottom strut appears. GTK uses either 0, 5 or 10 px of frame padding.
    require(158<=x<=172 and (46<=y<=61 or 84<=y<=99),'uncentered installation wizard')
    title=ocr(im,box((x,y),(275,48,717,131)),lang='chi_sim',mode=11,scale=2)
    require('选择安装方式' in title,'missing installation header')
    return x,y


def mode(im,origin):
    # Distinguish the two actual card states, not just the active primary action.
    selected=[]
    for y in (218,316):
        _,shade=color(im,box(origin,(292,y+2,909,y+84)),(239,250,245),tolerance=2)
        _,edge=color(im,box(origin,(289,y-1,914,y+88)),(12,136,104),tolerance=6)
        selected.append(shade>15500 and edge>850)
    _,primary=color(im,box(origin,(758,521,915,574)),(8,115,88),tolerance=4)
    if not any(selected) and primary<20:
        return 'empty'
    require(primary>3100 and sum(selected)==1,'ambiguous selected card or action')
    return 'clean' if selected[1] else 'preserve'


def inspect_disks(vm, origin, expected):
    """Open the read-only toolbar popover before selecting an installation policy."""
    x, y = origin
    vm.click(x + 715, y + 29)
    message = vm.wait('storage-before-install', r'检测到[0-9]+块磁盘|无法读取磁盘信息', 20, 1)
    require(f'检测到{expected}块磁盘' in message, 'incomplete disk inventory before installation')
    vm.key('esc')
    time.sleep(.5)
    with Image.open(vm.capture('storage-after-discovery')) as im:
        require(mode(im.convert('RGB'), origin) == 'empty', 'disk review changed installation policy')


# Exact pixels of the entire selected name, size, unit and device node in
# the two reviewed BIOS and UEFI runs. The 48 MiB decoy has another digest.
# This recognizer is only used on the fixed-size, synthetic writable test.
SYSTEM_LABELS = {
    "3fed8cf37c38067bd9064c029eff8e847f9d71da3bf4ee13a2ef8c5eabcf627f": "/dev/vdb",
    "5bfdb4242a9b07c96d5541faeffe1ae938756bbb32a43fe9a751da65b6a28be3": "/dev/vda",
}


def selected_label(frame):
    require(frame.size == (1280,800), 'wrong storage geometry')
    return hashlib.sha256(frame.convert("RGB").crop((517,79,674,101)).tobytes()).hexdigest()


def select_disposable_storage(vm):
    """Choose the disk by the visible selection, never by relative disk order."""
    media = json.loads((vm.out / 'live-media.json').read_bytes())
    writable = [disk['name'] for disk in media['drives'] if not disk['readonly']]
    cow = getattr(vm, 'cow_check', False)
    if cow:
        from storage_cow import validate_selection
        validate_selection(vm,media)
    require(vm.storage_check and vm.disk == vm.work / "disposable.qcow2"
            and vm.disk_gib == 48 and media["network"] == "none" and vm.size == (1280, 800)
            and (cow or writable == ["disposable.qcow2"]) and len(media["drives"]) == 5,
            "refusing a non-lab or ambiguous installation target")
    from interaction_gui import move
    for attempt in range(6):
        move(vm, 1200, 695)
        time.sleep(.65)
        with Image.open(vm.capture("storage-partition-" + str(attempt))) as frame:
            if cow:
                digest = selected_label(frame)
                target = SYSTEM_LABELS.get(digest)
                if target:
                    require(attempt > 0 and (target == "/dev/vdb" or getattr(vm,'replacement_check',False)),
                            "exercise a reversed, non-first system disk")
                    # Confirm the independent partition bar capacity label, in
                    # addition to QMP's exact 48 GiB virtual-size and device map.
                    sizes = [ocr(frame, (382,582,452,611), lang="eng", mode=7, scale=k) for k in (3,5)]
                    readback = next((v for v in sizes if re.search(r"48[.,]00GiB", v, re.I)), None)
                    require(readback is not None, "the filesystem size label disagrees with QMP")
                    with Image.open(vm.capture("storage-confirmed-device")) as second:
                        require(selected_label(second)==digest, "selection changed")
                    (vm.out/"storage-install-target.json").write_text(json.dumps(dict(
                        device=target, size_gib=48, selection_attempt=attempt, other_drives_readonly=False,
                        exact_visible_label_sha256=digest, independent_size_read=True,
                        device_serial="MingSystem", qmp_file="disposable.qcow2")))
                    return readback, target
            fields = [ocr(frame, (497, 72, 859, 107), lang="eng", mode=7, scale=k) for k in (3, 5)]
        for observed in fields:
            match = re.search(r"48[.,]00GiB\(/dev/(vd[ab])\)", observed, re.I)
            if match and not cow:
                target = "/dev/" + match.group(1).lower()
                (vm.out / "storage-install-target.json").write_text(json.dumps(
                    dict(device=target, size_gib=48, selection_attempt=attempt, other_drives_readonly=not cow)))
                return observed, target
        if attempt == 5:
            break
        # The list contains only validated temporary images. No host disks.
        # Selecting a row does not apply the erase policy or confirm installation.
        vm.click(566, 89)
        time.sleep(.3)
        vm.key("home")
        for _ in range(attempt):
            vm.key("down")
        vm.key("ret")
    raise RuntimeError("could not identify the unique 48 GiB virtual disk from the partition selector")


def summary_devices(review):
    # Test fixture identities only. Do not use for real-device discovery.
    return set(re.findall(r"/dev/(?:[sv]d[a-z]|nvme[0-9]+n[0-9]+|mmcblk[0-9]+)",review.lower()))


def disk_option(im):
    # The installer sometimes inserts a two-line disk overview, moving the
    # one visible option. Only recognize a complete unselected radio circle.
    require(im.size == (1280,800), 'unreviewed display geometry')
    hits = []
    for y in (137, 179, 180):
        if (all(min(im.getpixel((x,y))[:3]) > 248 for x in range(330,338))
                and all(125 <= im.getpixel((x,y))[0] <= 201 for x in (327,340))
                and all(min(im.getpixel((x,y))[:3]) > 226 for x in (325,342))):
            hits.append(y)
    require(hits and max(hits)-min(hits)<=1, 'no unique whole-disk selection')
    return 334, hits[-1]


def check_loader_target(vm, target):
    require(vm.storage_check and target in ('/dev/vda','/dev/vdb') and vm.firmware in ('uefi','bios'),
            'not the protected storage lab')
    with Image.open(vm.out/'layout.png') as frame:
        require(frame.size == (1280,800), 'unexpected layout size')
        # Isolate the disabled, plain-text path after the Chinese boot label.
        # OCR over the entire diagram merges vda with unrelated button text.
        readings = [ocr(frame, rect, lang="eng", mode=7, scale=n)
                    for rect in ((552,596,626,620),(551,591,651,618)) for n in (3,5)]
        lines = [ocr(frame, (364,591,835,620), lang=lang, mode=7, scale=3)
                 for lang in ("chi_sim+eng","eng")]
    observed = [re.findall(r'/dev/(?:[sv]d[a-z]+|nvme[0-9]+n[0-9]+)', line) for line in readings + lines]
    targets = {node for row in observed for node in row}
    matches = sum(row == [target] for row in observed)
    (vm.out/'storage-boot-selection.json').write_text(json.dumps(dict(
        firmware=vm.firmware, system_target=target, loader_targets=sorted(targets),
        matched=targets == {target} and matches>=2, matching_reads=matches, reviewed_before_installation=True)))
    require(targets == {target} and matches>=2, 'cannot prove that the visible bootloader disk matches the system disk')


def historical_loader(vm, target):
    require(vm.c04_layout_only and vm.storage_check and vm.firmware == 'bios'
            and target in ('/dev/vda', '/dev/vdb'), 'incorrect historical witness')
    with Image.open(vm.out / 'layout.png') as frame:
        require(frame.size == (1280, 800), 'layout changed')
        # Extract device names only. Distinct variants may include punctuation.
        fields = [ocr(frame, rect, lang='eng', mode=7, scale=n) for rect in
                  [(560, 592, 820, 617), (545, 586, 882, 621)] for n in (3, 5)]
    visible = set()
    for field in fields:
        visible.update(re.findall(r'/dev/(?:vd[a-b]|sd[a-z]|nvme[0-9]+n[0-9]+)\b', field))
    visible_target = next(iter(visible)) if len(visible) == 1 else None
    outcome = 'indeterminate' if not visible_target else 'matched' if target == visible_target else 'mismatched'
    (vm.out/'storage-c04-layout.json').write_text(json.dumps(dict(
        source='published-c04', firmware='bios', system_target=target, loader_target=visible_target,
        outcome=outcome, entered_account=False, installation_started=False, live_ui_only=True,
        all_secondary_disks_readonly=True, default_loader_unchanged=True), indent=2))
    print('C04 BIOS layout observation:', outcome, flush=True)


def select(vm,iso):
    require(vm.disk==vm.work/'disposable.qcow2' and vm.proc.poll() is None
            and vm.work.parent==Path('/tmp') and iso.name in ('ming-os-27.0.0-beta.2-amd64.iso',
                              'ming-os-27.0.0-beta.3-amd64.iso',
                              'ming-os-27.0.0-rc.1-amd64.iso',
                              'ming-os-27.0.0-rc.2-amd64.iso',
                              'ming-os-27.0.0-rc.3-amd64.iso',
                              'ming-os-27.0.0-amd64.iso'),
            'new Ming 27 installer test outside its disposable disk')
    media=json.loads((vm.out/'live-media.json').read_bytes())
    drive_count = 2
    if getattr(vm, 'storage_check', False):
        from storage_probe import windows_count
        drive_count += windows_count(vm)
    if getattr(vm, 'cow_check', False):
        from storage_cow import validate_selection
        validate_selection(vm, media)
    else:
        require(media['network']=='none' and len(media['drives']) == drive_count and
                [d['name'] for d in media['drives'] if not d['readonly']]==['disposable.qcow2'],
                'unexpected writable media')
    time.sleep(1)
    end=time.monotonic()+(25 if getattr(vm,'virgl_phase',None)=='live' else 0)
    while True:
        with Image.open(vm.capture('live')) as raw:
            im=raw.convert('RGB')
        try:
            origin=location(im)
        except RuntimeError:
            # A display mode change can arrive after the first text. Do
            # not interact with a clipped or still-resizing installation.
            if time.monotonic()>=end:
                raise
            time.sleep(1.2)
            continue
        require(mode(im,origin)=='empty','installer default must not erase anything')
        break
    x,y=origin
    if getattr(vm, 'storage_check', False) and not getattr(vm, 'c04_layout_only', False):
        inspect_disks(vm, origin, drive_count - 1)
    for attempt in range(2):
        vm.click(x+495,y+364)
        # The WM can still be painting the focus/selection transition on
        # instruction-emulated machines. Never send another click based on
        # a partial frame. Require the card and action to agree twice.
        emulation=str(getattr(vm,"compat_check","")).startswith("amd-")
        time.sleep(1.6 if emulation else .8)
        until=time.monotonic()+(12 if emulation else 3)
        previous=None
        while True:
            with Image.open(vm.capture('mode-'+str(attempt))) as raw:
                current=raw.convert('RGB')
            try:
                result=mode(current,origin)
            except RuntimeError:
                result=None
            if result and previous==result:
                break
            require(time.monotonic()<until,'unstable installer selection; no continuation')
            previous=result
            time.sleep(.45 if emulation else .18)
        if result!='empty':
            break
    require(result=='clean','whole disk option not selected')
    (vm.out/'wizard.json').write_text(json.dumps(dict(origin=origin,default='empty',
        chosen=result,attempts=attempt+1,blank_disk_only=True)))
    vm.click(x+828,y+548)
    if emulation:
        # A load-heavy TCG session may still be rendering or miss the first
        # button event. A second attempt is permitted only on the exact same
        # mode page with the clean card and its non-destructive Next button.
        from interaction_gui import move
        move(vm,1211,681)
        time.sleep(6)
        def unchanged():
            with Image.open(vm.capture('after-mode')) as image:
                screen=image.convert('RGB')
            try:
                if screen.size!=(1280,800) or mode(screen,origin)!='clean':
                    return False
                if getattr(vm,'compat_check',None) in ('amd-fx','amd-piledriver'):
                    from live_startup_observer import failed
                    if failed(screen):
                        return False
                label=ocr(screen,box(origin,(275,48,717,131)),lang='chi_sim',mode=11,scale=2)
                caption=ocr(screen,box(origin,(758,521,915,574)),lang='chi_sim',mode=7,scale=4)
                return '选择安装方式' in label and '选择安装位置' in caption
            except RuntimeError:
                return False
        if unchanged():
            time.sleep(2)
            if unchanged():
                vm.click(x+828,y+548)
                print('Confirmed same unadvanced mode page before a second Next',flush=True)


def name_box(im):
    rect, n = color(im, (295,68,533,160), (38,112,158), 5)
    x, y, r, b = rect
    require(im.size == (1280,800) and n > 280 and 185 <= r-x <= 210 and 19 <= b-y <= 32,
            "full name did not receive focus")
    return rect


def confirmed_name(im, rect):
    import hashlib
    x, y, r, b = rect
    pixels = im.convert("RGB").crop((x+3,y+4,x+69,y+20))
    verified = (hashlib.sha256(pixels.tobytes()).hexdigest() ==
                "4a97815ff340086cf8694b59d7cebf4c45d72e799055b66d0df4bee11827e855"
                or "mingtester" in ocr(im,(x+1,y+1,r-1,b-1),lang="eng",mode=7,scale=3).lower())
    return verified and all(color(im, (x+200,y+d-7,x+240,y+d+33),
                                  (39,174,96),8)[1] > 160 for d in (0,61,122))


def field_origin(vm):
    # TCG can leave the last character unpainted. Never advance to a password
    # until the actual synthetic name and all three positive marks are observed.
    frame = vm.out / "account-name.png"
    retry = False
    for readback in range(10):
        with Image.open(frame) as im:
            box = name_box(im)
            if confirmed_name(im, box):
                (vm.out/'fixture-name-check.json').write_text(json.dumps({
                    'observations':readback+1, 'reentered':retry, 'fields_checked':3,
                    'before_password':True, 'verified':True}))
                return box[0], box[1]+183
        if readback == 4:
            # Focus is still on the verified full-name field. Replace only
            # this test name before any credential exists on the form.
            vm.key('ctrl+a')
            for letter in 'mingtester':
                vm.key(letter)
                time.sleep(.15)
            retry = True
        if readback < 9:
            time.sleep(.9)
            frame = vm.capture('fixture-name-readback')
    raise RuntimeError("synthetic account name or generated field checks not confirmed")


def confirm_entry(vm,origin,index):
    """Verify the target field in private RAM. No frame or text is exported."""
    import os
    x,y=origin
    x+=206*min(index,1)
    if index in (0,1):
        vm.click(x+70,y+12)
    deadline=time.monotonic()+16
    while time.monotonic()<deadline:
        time.sleep(.55)
        with os.fdopen(os.memfd_create("fixture-selection",os.MFD_CLOEXEC),"w+b") as buf:
            vm.call("screendump",filename=f"/proc/{os.getpid()}/fd/{buf.fileno()}")
            buf.seek(0)
            with Image.open(buf) as im:
                require(im.size==(1280,800),"unexpected guest geometry")
                if index in (0,1):
                    border=color(im,(x-4,y-6,x+205,y+31),(38,112,158),5)[1]
                    if border>280:
                        return
                else:
                    # A green validation icon proves Calamares itself found
                    # matching acceptable entries. Do not infer it from timing.
                    if color(im,(x+200,y-9,x+245,y+34),(39,174,96),10)[1]>150:
                        return
    raise RuntimeError(("first field not focused","second field not focused",
                        "Calamares did not confirm the two entries")[index])


def page_state(im):
    """Classify only the sidebar and footer. Never log or save account form text."""
    require(im.size==(1280,800),"unexpected form size")
    active=(8,115,88)
    selected=[]
    for step,y in (("user",209),("summary",250),("install",291)):
        if color(im,(141,y-9,191,y+9),active,7)[1]>720:
            selected.append(step)
    return dict(step=selected[0] if len(selected)==1 else "other",
                action_green=color(im,(945,603,1052,665),active,25)[1]>750,
                action_disabled=color(im,(945,603,1052,665),(231,237,234),2)[1]>950)


def await_summary(vm):
    """Observe form progress without replaying the destructive confirmation."""
    import os
    states=[]
    end=time.monotonic()+75
    repeated=False
    while time.monotonic()<end:
        time.sleep(1.25)
        with os.fdopen(os.memfd_create("fixture-review",os.MFD_CLOEXEC),"w+b") as buf:
            vm.call('screendump',filename=f"/proc/{os.getpid()}/fd/{buf.fileno()}")
            buf.seek(0)
            with Image.open(buf) as im:
                state=page_state(im)
                if states and all(states[-1].get(k)==v for k,v in state.items()):
                    states[-1]["frames"]+=1
                else:
                    states.append(dict(state,frames=1))
                (vm.out/"compat-form.json").write_text(json.dumps(states))
                if state["step"]=="summary" and states[-1]["frames"]>=2:
                    return
                if state["step"]=="install":
                    raise RuntimeError("unexpected installer transition")
                if (not repeated and state["step"]=="user" and state["action_green"]
                        and not state["action_disabled"] and states[-1]["frames"]>=5):
                    # Both the user step and its own marked Next button must
                    # still be present. Never retry Install or any other key.
                    caption=ocr(im,(950,613,1049,656),"chi_sim",7,4)
                    if "下一步" in caption:
                        repeated=True
                        vm.key("alt+n")
    raise RuntimeError("TCG account form did not reach the summary safely")
