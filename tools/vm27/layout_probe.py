"""Offline RC acceptance. Host QMP mouse/keyboard and RGB only, no injected guest code."""
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re
import time

from PIL import Image, ImageChops, ImageStat

from coordinates import layout
import qinglan_pixels as ql
from interaction_gui import blue, difference, green, move
from run import normal_power, signin
from update_fixture import appliance, identity, require
from update_gui import center, color, ocr


SIZE = (1280, 800)
MODES = ("split", "classic", "unified")
TILES = ((50, 142, 226), (6, 111, 199), (7, 132, 105), (129, 96, 191),
         (221, 115, 87), (82, 105, 120))
PIN = Path(__file__).with_name("layout-candidate")


def check_vm(vm, phase):
    build = identity(vm)
    fields = PIN.read_text().split()
    require(len(fields) == 3 and re.fullmatch("[0-9]+", fields[0])
            and fields[1:] == [build["source_commit"], build["iso_sha256"]]
            and re.fullmatch("[0-9a-f]{40}",fields[1]) and re.fullmatch("[0-9a-f]{64}",fields[2])
            and build["version"] == "27.0.0-rc.3" and build["profile"] == "beta-candidate"
            and build["release_eligible"] is True and build["architecture"] == "amd64"
            and re.fullmatch("2700-rc3-" + fields[1][:12] + r"-[0-9]{8}T[0-9]{6}Z", build["build_id"]),
            "incorrect layout candidate")
    require(phase in ("installed", "setup-resume", "restarted") and os.environ.get("CI") == "true"
            and vm.layout_check and not any((vm.metrics, vm.extended, vm.flags))
            and (phase == "restarted" or vm.size == SIZE) and vm.memory == 2048 and vm.firmware == "bios",
            "unexpected layout VM")
    expected = ["qemu-system-x86_64", "-machine", "q35,accel=kvm", "-cpu", "host",
                "-m", "2048", "-smp", "4", "-vga", "std", "-display", "none", "-nic", "none",
                "-no-reboot", "-device", "qemu-xhci", "-device", "usb-tablet",
                "-qmp", f"unix:{vm.work}/qmp,server=on,wait=off", "-drive",
                f"file={vm.disk},if=virtio,format=qcow2", "-serial", f"file:{vm.work}/{phase}.serial",
                "-boot", "order=c"]
    wizard = json.loads((vm.out/"wizard.json").read_bytes())
    require(vm.proc.args == expected and wizard.get("blank_disk_only") is True
            and wizard.get("default") == "empty", "not the blank disk test path")
    for name in ("live", "installed", phase):
        record = json.loads((vm.out/f"{name}-media.json").read_bytes())
        require(record["network"] == "none" and record["memory_mib"] == 2048
                and record["phase"] == name, "unexpected guest hardware")
        if name != "live":
            require(record["drives"] == [dict(name="disposable.qcow2", type="qcow2", readonly=False)],
                    "installation medium not removed")
    vm.alive()
    return dict(iso_run=fields[0], source_commit=fields[1], iso_sha256=fields[2], build_id=build["build_id"])


def stage(vm, name, **data):
    vm.layout_report.update(stage=name, **data)
    (vm.out/"layout-summary.json").write_text(json.dumps(vm.layout_report, indent=2))
    print("Layout check", name, flush=True)


def frame(vm):
    vm.alive()
    path = vm.work/"layout.ppm"
    vm.call("screendump", filename=str(path))
    with Image.open(path) as raw:
        require(raw.size == SIZE, "unexpected guest resolution")
        return raw.convert("RGB")


def keep(vm, name, image):
    dest = vm.out/f"layout-verified-{name}.png"
    image.save(dest)
    vm.layout_report["frames"][name] = hashlib.sha256(dest.read_bytes()).hexdigest()
    stage(vm, name)


def wait(vm, name, matches, timeout=16):
    # No image from an ambiguous state (in particular a login frame) is exported.
    stage(vm, "waiting-" + name)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        time.sleep(.45)
        image = frame(vm)
        if matches(image):
            keep(vm, name, image)
            return image
    desktop_checks = {"first-desktop", "unified-desktop", "split-desktop", "settings-classic",
                      "settings-unified", "settings-split", "restarted-without-oobe"}
    if vm.layout_report.get("offline_skip") and (name in desktop_checks or "-to-" in name):
        # The disposable guest has no network. Keep only a positively
        # identified desktop or appearance panel, never an unknown prompt.
        known = next((m for m in MODES if picker(image, m)), None)
        visible = [m for m, plan in plans(vm).items() if dock_visible(image, plan)]
        clean = (blue(image, (42, 32, 105, 91)) > 600
                 and green(image, (42, 250, 105, 312)) > 700
                 and color(image, (350, 120, 940, 650), (255, 255, 255), 5)[1] < 1200)
        if known or clean:
            keep(vm, "partial-" + name, image)
        stage(vm, "failed-" + name, observed_picker=known, observed_docks=visible)
    raise RuntimeError("unverified guest state: " + name)


def near(actual, expected, tolerance=10):
    return max(abs(a-b) for a, b in zip(actual, expected)) <= tolerance


def picker(image, mode):
    """Measure the six-tile pitch independently of thumbnail width and placement.

    The 312x48 artwork may be scaled again by GTK. In the first-run window
    it fills a wider column, while in Settings it keeps its natural size.
    """
    offset, mark = {"split": (94, 10), "classic": (48, 5), "unified": (91, 48)}[mode]
    left = image.width // 5
    area = image.crop((left, 45, image.width, image.height - 45))
    diff = ImageChops.difference(area, Image.new("RGB", area.size, TILES[0]))
    r, g, b = diff.split()
    mask = ImageChops.lighter(r, ImageChops.lighter(g, b)).point(lambda n: 255 if n <= 8 else 0)
    seen, hits = set(), set()
    for match in re.finditer(b"\xff{9,31}", mask.tobytes()):
        row, col = divmod(match.start(), area.width)
        px, py = left + col + 6, row + 45
        start, count = color(image, (px-22, py-30, px+26, py+30), TILES[0], 8)
        if count < 78 or start in seen:
            continue
        seen.add(start)
        x0, cy = center(start)
        end, count = color(image, (x0+60, cy-16, min(image.width, x0+188), cy+17), TILES[-1], 8)
        if count < 78 or abs(center(end)[1]-cy) > 2:
            continue
        scale = (center(end)[0] - x0) / 90
        if not .78 <= scale <= 1.85:
            continue
        if not all(near(image.getpixel((round(x0+18*i*scale), cy)), rgb)
                   for i, rgb in enumerate(TILES)):
            continue
        # Both ends of the painted plate disambiguate classic and unified:
        # those two modes have identical M-to-first-tile spacing.
        x, y = round(x0 - (offset+7)*scale), round(cy - 24*scale)
        w, h = round(312*scale), round(48*scale)
        if not (0 < x <= image.width-w and 10 < y < image.height-h-38):
            continue
        if not all(near(image.getpixel((x+round(dx*scale), y+round(4*scale))),
                        (170, 211, 195), 12) for dx in (16, 295)):
            continue
        badge = (x+round(mark*scale), y+round(16*scale),
                 x+round((mark+16)*scale), y+round(32*scale))
        if color(image, badge, (6, 117, 99), 10)[1] >= 70*scale*scale:
            hits.add((x, y, w, h))
    return hits.pop() if len(hits) == 1 else None


def radio_points(image, origin, welcome=False):
    """Locate three distinct, equally spaced label runs under the measured artwork."""
    x, y, width, height = origin
    cx = x+width//2
    if welcome:
        half = max(210, width//2+3)
        left, right = cx-half, cx+half
    else:
        left, right = max(image.width//5, cx-460), min(image.width, cx+305)
    top = y+height+7
    area = image.crop((left, top, right, top+42))
    mask = area.convert("L").point(lambda n: 255 if n < 157 else 0)
    columns = [i for i, hit in enumerate(mask.getprojection()[0]) if hit]
    runs = []
    for i in columns:
        if not runs or i - runs[-1][1] > 24:
            runs.append([i, i])
        runs[-1][1] = i
    points = []
    for start, end in runs:
        if 27 <= end-start <= 120:
            bounds = mask.crop((start, 0, end+1, area.height)).getbbox()
            if 9 <= bounds[3]-bounds[1] <= 38:
                points.append((left + (start+end)//2, top + center(bounds)[1]))
    require(len(points) == 3, "did not locate all three radio buttons")
    (ax, ay), (bx, by), (dx, dy) = points
    require(95 <= bx-ax <= 355 and abs((dx-bx)-(bx-ax)) < 30
            and ax < cx-80 and dx > cx+20 and max(ay, by, dy)-min(ay, by, dy) < 9,
            "ambiguous layout radio row")
    return dict(zip(MODES, points))


def footer_bounds(image):
    w, h = image.size
    # The primary button is the only filled green action at the card's bottom right.
    compact = w < 1200 or h < 800
    right = (w + min(996, w - (64 if compact else 80)))//2 - (34 if compact else 50)
    # The in-page picker now shows a Save label above the global footer.
    # The final few antialiased label pixels have the same green as Next.
    # Limit the search to the card's anchor band, still checking shape,
    # both side edges, fill density, hover and ambiguity inside that band.
    bottom = (h + min(596, h-54))//2 - (24 if compact else 30)
    area = (right-220, bottom-68, right+12, min(h-5, bottom+6))
    candidates = []
    for rgb in ((8, 115, 88), (6, 94, 73)):
        bounds, count = color(image, area, rgb, 5)
        width, height = bounds[2]-bounds[0], bounds[3]-bounds[1]
        if (count > 2600 and 90 < width < 198 and 34 < height < 65
                and abs(bounds[2]-right) <= 8 and count > width*height*.55):
            # Adjacent label pixels must not expand a button into a false target.
            strip = (bounds[0]+10, bounds[1]+8, bounds[2]-10, bounds[1]+10)
            if color(image, strip, rgb, 8)[1] >= (width-20)*1.8:
                candidates.append(bounds)
    require(len(candidates) == 1, "unexpected first-run footer")
    return candidates[0]


def footer(image):
    return center(footer_bounds(image))


def oobe_page(image, pattern):
    w, h = image.size
    card = (w//2, h//2-255, min(w-40, w//2+470), h//2+190)
    text = (w//2+12, h//2-245, min(w-35, w//2+475), h//2+32)
    return (color(image, card, (255, 255, 255), 5)[1] > 100000
            and re.search(pattern, ocr(image, text, mode=6, scale=3), re.I))


def report_button(image):
    """Locate the optional on-device report only on the verified storage page."""
    require(image.size == SIZE and oobe_page(image, "存储|文件管理器|本机文件"), "wrong onboarding page")
    # The report is an unfilled Gtk.Button. Only the account button on a
    # different page uses the mint fill. Locate its green ink, then check
    # the single-line caption with enough margin for antialiased strokes.
    region = (643, 265, 1100, 548)
    (x, y, right, bottom), ink = color(image, region, (8, 115, 88), 14)
    if (72 <= right-x <= 145 and 10 <= bottom-y <= 24 and 25 <= ink <= 740):
        box = (x-11, y-9, right+17, bottom+9)
        for scale in (4, 3):
            label = ocr(image, box, lang="chi_sim", mode=7, scale=scale)
            if re.search("查看本机|本机兼容|兼容性", label):
                return center((x, y, right, bottom))
    for shade in ((225, 244, 236), (198, 235, 219)):
        bounds, n = color(image, region, shade, 2)
        w, h = bounds[2]-bounds[0], bounds[3]-bounds[1]
        if 104 <= w <= 208 and 30 <= h <= 62 and n > w*h*.48:
            label = ocr(image, bounds, mode=7, scale=4)
            if re.search("本机兼容|查看本机|兼容性", label):
                return center(bounds)
    raise RuntimeError("missing the local compatibility report entry")


def report_markers(image):
    # A fullscreen parent need not have a centered transient on every WM.
    # Keep only recognized categories, never the OCR output. All required
    # labels must be visible on the *same* frame.
    tags = set()
    for box, mode, scale in (((285, 56, 995, 628), 11, 2),
                             ((0, 0, *SIZE), 11, 2),
                             ((0, 0, *SIZE), 6, 2)):
        text = ocr(image, box, lang="chi_sim", mode=mode, scale=scale)
        for key, label in (
            ("scope", "虚拟环境|本机检测|逐项查看结果|项受限"),
            ("cpu", "处理器|指令集|计算与存储"),
            ("devices", "内存|磁盘|图形与声音"),
            ("state", "已识别|驱动已加载|尚未检测|未测试|不适用|检查通过|受限"),
            ("modal", "仅在本机读取|不修改设备|查看检测依据|兼容性报告|重测复制"),
            ("busy", "正在检查本机"),
            ("error", "未能完成检测|暂时无法显示报告|稍后重测"),
            ("storage", "认识.*我的存储|本机兼容性|本机文件|查找文档")):
            if re.search(label, text):
                tags.add(key)
        if {"scope", "cpu", "devices", "state"} <= tags:
            break
    return tags


def report_visible(image):
    return {"scope", "cpu", "devices", "state"} <= report_markers(image)


def report_centered(image):
    (x, y, right, bottom), count = color(image, (0, 0, *image.size), (255, 255, 255), 2)
    return (abs(x+right-image.width) <= 2 and abs(y+bottom-image.height) <= 2
            and abs(right-x-660) <= 2 and abs(bottom-y-640) <= 2 and count > 170000)


def open_report(vm, storage):
    target = report_button(storage)
    vm.click(*target)
    stage(vm, "waiting-compatibility", report_target=target)
    deadline = time.monotonic() + 39
    while time.monotonic() < deadline:
        time.sleep(.55)
        image = frame(vm)
        tags = report_markers(image)
        if {"scope", "cpu", "devices", "state"} <= tags:
            keep(vm, "compatibility", image)
            require(report_centered(image), "compatibility report not centered above onboarding")
            stage(vm, "report-geometry", report_centered=True)
            return
        if sorted(tags) != vm.layout_report.get("report_markers"):
            stage(vm, "inspecting-compatibility", report_markers=sorted(tags))
    # A diagnostic is limited to an identified, noninteractive local report
    # or to the *same* previously accepted storage page. Never accept these
    # as proof of a successful probe or save uncertain surfaces.
    if ("modal" in tags and tags & {"cpu", "devices", "state", "error", "busy"}
            or "storage" in tags and oobe_page(image, "我的存储|文件管理器")):
        keep(vm, "report-incomplete", image)
    raise RuntimeError("local report did not show all required fields")


def skip_login_target(image):
    # The trailing arrow and keyboard focus ring are not part of the
    # caption. Compare the actual four glyphs to the independent GTK
    # reference (setup/welcome-scallion.png from native run 52094577018).
    # Try caption-only OCR as well for changes in font rasterization.
    bounds = footer_bounds(image)
    x, y, right, bottom = bounds
    require(139 <= right-x <= 166, "missing skip action")
    red = image.crop((x+19, y+6, right-54, bottom-6)).getchannel("R")
    ink = red.point(lambda n: 255 if n > 191 else 0)
    require(ink.getbbox() is not None, "empty skip action")
    label = ink.crop(ink.getbbox())
    exact = (label.size == (58, 14) and hashlib.sha256(label.tobytes()).hexdigest() ==
             "3cf09ba10c02e5cfddcda8b2ed83821cc1d39e82202f84cdef114af81d87fa5c")
    if not exact:
        dark = red.point(lambda n: 255-n)
        require(any("跳过登录" in ocr(dark, (0, 0, *dark.size), lang="chi_sim", mode=7, scale=s)
                    for s in (4, 3)), "missing offline skip label")
    return center(bounds)


def pending_setup(g):
    """Read only committed choices from a stopped synthetic installation."""
    answer = "/home/.ming-first-run/answer"
    require(g.is_file(answer) and g.realpath(answer) == answer and g.filesize(answer) == 35
            and g.pread(answer, 1, 0) == b"P", "first setup was incorrectly marked finished")

    def private_json(filename):
        path = "/home/mingtester/" + filename
        require(g.is_file(path) and g.realpath(path) == path and 0 < g.filesize(path) < 1048576,
                "missing first-setup progress")
        data = json.loads(g.read_file(path))
        require(isinstance(data, dict), "invalid first-setup progress")
        return data

    data = private_json(".config/ming/settings.json")
    state = private_json(".local/state/ming/oobe-progress.json")
    oobe = data.get("oobe", {})
    # The storage page retains its original internal name "account".
    require(state.get("page") == "account" and state.get("shortcut") is False
            and oobe.get("completed") is not True and oobe.get("language") == "zh-CN"
            and bool(oobe.get("timezone")) and oobe.get("care_choice") is False
            and data.get("dock", {}).get("layout") == "classic", "lost unfinished first-setup choices")
    return {"pending": True, "page": "storage", "layout": "classic", "prior_answers": True}


def resume_setup(vm, login, proof):
    """Cycle only the isolated guest, without altering the first-run settings or ticket."""
    require(check_vm(vm, "installed") == proof, "wrong setup installation")
    stage(vm, "interrupting-storage")
    vm.call("system_powerdown")
    require(vm.proc.wait(timeout=125) == 0, "guest did not shut down normally during first setup")
    vm.stream.close()
    vm.sock.close()
    with appliance(vm, True) as (g, _):
        pending = pending_setup(g)
    stage(vm, "pending-at-shutdown", pending_readback=pending)
    vm.boot("setup-resume")
    require(check_vm(vm, "setup-resume") == proof, "resume used different media")
    # The same local account has to authenticate again. The in-memory
    # greeter check refuses unknown/nonempty surfaces and never exports them.
    login()
    resumed = wait(vm, "resumed-storage",
                   lambda im: oobe_page(im, "认识.*存储|文件管理器"), timeout=65)
    require(report_button(resumed) == tuple(vm.layout_report["report_target"]),
            "did not resume at the storage page")
    stage(vm, "interruption-resumed", unfinished_resumed=True)
    return resumed


def onboarding(vm, login):
    proof = check_vm(vm, "installed")
    vm.layout_report = dict(**proof, passed=False, memory_mib=2048, network="none", frames={})
    wait(vm, "welcome", lambda im: oobe_page(im, "欢迎|MingOS|连接网络|选择桌面外观"))
    for name, text in (("language", "语言|简体中文"), ("timezone", "时区|上海|北京")):
        vm.key("ret")
        wait(vm, name, lambda im: oobe_page(im, text))
    vm.key("ret")
    before = wait(vm, "appearance-default", lambda im: picker(im, "split") and oobe_page(im, "外观|主题|浅色"))
    vm.click(*radio_points(before, picker(before, "split"), True)["classic"])
    selected = wait(vm, "appearance-classic", lambda im: picker(im, "classic"))
    vm.click(*footer(selected))
    for name, text in (("care", "关怀|对比度|动画"), ("storage", "存储|文件管理器|本机文件"),
                       ("offline-account", "Scallion|账户设置|订阅"), ("quickstart", "快速上手|智能搜索|控制中心"),
                       ("complete", "准备就绪|设置完成|以后可以在设置中心")):
        current = wait(vm, name, lambda im: oobe_page(im, text))
        if name == "storage":
            open_report(vm, current)
            vm.key("esc")
            wait(vm, "storage-return", lambda im: oobe_page(im, text))
            resumed = resume_setup(vm, login, proof)
            vm.click(*footer(resumed))
            stage(vm, "optional-report-returned", offline_compatibility=True)
            continue
        if name == "offline-account":
            vm.click(*skip_login_target(current))
            continue
        vm.key("ret")
    stage(vm, "first-login-completed", offline_skip=True)


def plans(vm):
    original = layout(vm)  # Also checks reference 1280 x 800 geometry against the shipped shell.
    from ming_shell.layout27 import layout as compute
    result = {mode: compute((0, 0, *SIZE), 10, {"layout": mode}) for mode in MODES}
    require(result["split"] == original and result["classic"].surface == (0, 740, 1280, 60)
            and result["unified"].surface == (171, 724, 938, 60), "unexpected default density")
    return result


def around(point, radius=19):
    x, y = point
    return x-radius, y-radius, x+radius, y+radius


def dock_visible(image, plan):
    """Three app identities, status ink and a continuous light strip in the joined modes."""
    if (color(image, around(plan.start), (130, 214, 212), 9)[1] < 85
            or blue(image, around(plan.center(0))) < 280
            or color(image, around(plan.center(8)), (23, 169, 170), 10)[1] < 44):
        return False
    x, y, w, h = plan.right
    clock = image.crop((x+w-140, y+6, x+w-32, y+h-6)).convert("L")
    if sum(clock.histogram()[:130]) < 55:
        return False
    if plan.joined:
        left, top, width, height = plan.surface
        strip = image.crop((left+32, top+3, left+width-32, top+7)).convert("L")
        if sum(strip.histogram()[160:]) < strip.width * 3.5:
            return False
    return True


def desktop(image, plan):
    return (dock_visible(image, plan) and blue(image, (42, 32, 105, 91)) > 600
            and green(image, (42, 250, 105, 312)) > 700
            and color(image, (650, 180, 1100, 550), (255, 255, 255), 4)[1] < 75000)


def appearance_point(image):
    """Use the actual sidebar label or the home page shortcut, not a guessed titlebar offset."""
    for region, wanted in (((30, 70, 304, 650), ("外观与指针", "外观与", "与指针")),
                           ((775, 100, 1240, 680), ("打开外观",))):
        for mode in (6, 11):
            data = ocr(image, region, lang="chi_sim", mode=mode, scale=3, tsv=True)
            rows = {}
            for token in csv.DictReader(io.StringIO(data), delimiter="\t"):
                if token["level"] == "5" and token["text"]:
                    key = tuple(token[k] for k in ("block_num", "par_num", "line_num"))
                    rows.setdefault(key, []).append(token)
            for row in rows.values():
                line = "".join(t["text"].strip() for t in row)
                if any(label in line for label in wanted):
                    token = next((t for t in row if "观" in t["text"] or "指" in t["text"]), None)
                    if token:
                        return tuple(region[i] + (int(token[k])+int(token[n])//2)//3
                                     for i, (k, n) in enumerate((("left", "width"), ("top", "height"))))
    raise RuntimeError("could not identify Settings appearance entry")


def actions(image, origin):
    """The only suggested action just below the three checkbuttons is Save."""
    x, y, width, height = origin
    cx, base = x+width//2, y+height
    box = (cx+5, base+42, min(cx+460, image.width), base+135)
    for rgb in ((47, 138, 125), (8, 115, 88), (0, 125, 101)):
        bounds, count = color(image, box, rgb, 10)
        w, h = bounds[2]-bounds[0], bounds[3]-bounds[1]
        if 750 < count and 45 <= w <= 115 and 26 <= h <= 66:
            save = center(bounds)
            # Locate the adjacent Cancel label itself. It can have a different
            # width from Save. Never infer a click from Save's width alone.
            left = bounds[0]-w-16
            top = bounds[1]+4
            crop = image.crop((left, top, bounds[0]-7, bounds[3]-4)).convert("L")
            ink = crop.point(lambda n: 255 if n < 152 else 0).getbbox()
            if not ink or not (13 <= ink[2]-ink[0] <= w and 8 <= ink[3]-ink[1] <= h-9):
                continue
            px, py = center(ink)
            if abs(top+py-save[1]) <= 6:
                return (left+px, top+py), save
    return None


def settings(vm, all_plans, initial):
    plan = all_plans[initial]
    require(desktop(frame(vm), plan), "Settings icon not located on the expected desktop")
    vm.click(*plan.center(8))
    vm.wait("layout-private-settings", "常用操作|网络与蓝牙|外观与指针|打开外观", 35, 1)
    time.sleep(.6)
    home = frame(vm)
    if not picker(home, initial):
        vm.click(*appearance_point(home))
    move(vm, 645, 25)
    return wait(vm, "settings-" + initial, lambda im: picker(im, initial) and dock_visible(im, plan))


def choose(vm, all_plans, image, previous, mode, cancel=False):
    before = picker(image, previous)
    require(before and not actions(image, before), "picker not in saved state")
    point = radio_points(image, before)[mode]
    fresh = frame(vm)
    require(picker(fresh, previous) == before and radio_points(fresh, before)[mode] == point,
            "layout choices moved before selection")
    vm.click(*point)
    move(vm, 645, 25)

    def dirty(im):
        origin = picker(im, mode)
        return origin and actions(im, origin) and dock_visible(im, all_plans[mode])

    prefix = previous + "-to-" + mode + ("-cancel-test" if cancel else "")
    preview = wait(vm, prefix + "-preview", dirty)
    controls = actions(preview, picker(preview, mode))
    fresh = frame(vm)
    require(dirty(fresh) and actions(fresh, picker(fresh, mode)) == controls,
            "save or cancel moved before selection")
    vm.click(*controls[0 if cancel else 1])
    move(vm, 645, 25)
    target = previous if cancel else mode

    def applied(im):
        origin = picker(im, target)
        return origin and not actions(im, origin) and dock_visible(im, all_plans[target])

    return wait(vm, prefix + ("-cancelled" if cancel else "-saved"), applied)


def check_entries(vm, plan):
    for label, point, pattern in (
            ("start", plan.start, "常用应用|最近使用|全部应用"),
            ("tray", plan.control, "控制中心|勿扰模式|全部设置")):
        baseline = frame(vm)
        region = ((plan.panel_left+40, 264, plan.panel_left+450, 634) if label == "start" else
                  (plan.right[0]-20, 404, plan.right[0]+195, 646))
        vm.click(*point)
        vm.wait("layout-private-" + label, pattern, 20, 1)
        image = frame(vm)
        require(dock_visible(image, plan) and difference(image, baseline, region) > 12,
                "menu or Dock missing")
        keep(vm, plan.mode + "-" + label, image)
        vm.key("esc")
        wait(vm, plan.mode + "-" + label + "-closed", lambda im:
             desktop(im, plan) and difference(im, baseline, region) < 4)


def check_app_pins(vm, plan):
    """Observe actual running markers, including applications sharing a GTK process."""
    observed = []
    for name, index in (("papyrus", 4), ("photos", 5), ("recorder", 6), ("terminal", 7)):
        original = frame(vm)
        require(desktop(original, plan), "not on the expected desktop")
        vm.click(*plan.center(index))
        move(vm, 1090, 630)
        stage(vm, "checking-pin-" + name)
        deadline = time.monotonic()+25
        while time.monotonic() < deadline:
            time.sleep(.45)
            candidate = frame(vm)
            if (difference(original, candidate, (197, 130, 1010, 583)) > 12 and
                    ql.only_running_pin(candidate, plan, index)):
                # Keep only the strip. Never export the contents of an editor or shell.
                keep(vm, "pin-" + name, candidate.crop((0, 716, 1280, 800)))
                observed.append(name)
                break
        else:
            keep(vm, "pin-mismatch-" + name, candidate.crop((0, 716, 1280, 800)))
            raise RuntimeError("active window did not match pinned " + name)
        vm.key("alt+f4")
        stage(vm, "closing-pin-" + name)
        deadline = time.monotonic()+16
        while time.monotonic()<deadline:
            time.sleep(.45)
            candidate = frame(vm)
            if (desktop(candidate, plan) and not ql.only_running_pin(candidate, plan, index)
                    and difference(original, candidate, (197, 130, 1010, 583)) < 4):
                break
        else:
            raise RuntimeError("pinned application did not close")
    stage(vm, "checked-app-pins", verified_pins=observed)


def fullscreen(vm, plan):
    """Exercise the real browser F11 path without any guest-side control utility."""
    original = frame(vm)
    require(desktop(original, plan) and blue(original, (43, 137, 102, 204)) > 900,
            "browser shortcut absent")
    vm.click(74, 170)
    move(vm, 211, 754)
    vm.wait("layout-private-browser", "搜索网页|常用网站|输入关键词|Scallion|起始页|个人收藏", 65, 2)

    def home(im):
        return color(im, (420, 170, 1240, 674), (17, 106, 82), 6)[1] > 1100

    def visible(im):
        return home(im) and dock_visible(im, plan) and ql.pinned_browser(im, plan)

    def hidden(im):
        return (home(im) and color(im, around(plan.start), (130, 214, 212), 9)[1] < 8
                and all(min(ImageStat.Stat(im.crop(box)).mean) > 205 for box in
                        ((5, 744, 29, 795), (1241, 744, 1265, 795), (380, 739, 900, 799))))

    try:
        wait(vm, "windowed", visible)
    except RuntimeError:
        current = frame(vm)
        if home(current) and re.search("搜索网页|常用网站|输入关键词", ocr(current, (128, 109, 1152, 672), mode=11)):
            keep(vm, "browser-unmatched", current)
        raise
    vm.key("f11")
    time.sleep(1.5)
    full = wait(vm, "fullscreen", hidden)
    vm.key("meta_l+h")
    hotkey = wait(vm, "manual-reveal", visible, 6)
    vm.key("esc")
    dismissed = wait(vm, "escape-hide", hidden, 6)
    move(vm, 211, 799)
    edge = wait(vm, "bottom-edge-reveal", visible, 6)
    move(vm, 211, 686)
    away = wait(vm, "auto-hide", hidden, 6)
    variations = [difference(full, im, (52, 140, 1228, 660)) for im in (hotkey, dismissed, edge, away)]
    require(max(variations) < 2, "fullscreen canvas moved under the temporary Dock")
    vm.key("f11")
    wait(vm, "window-restored", visible)
    vm.key("meta_l+comma")
    wait(vm, "desktop-restored", lambda im: desktop(im, plan))
    # Activate the original pinned task, without opening a new URL or tab.
    vm.click(*plan.center(1))
    move(vm, 211, 686)
    wait(vm, "pinned-browser-restored", visible)
    vm.key("meta_l+comma")
    wait(vm, "final-desktop", lambda im: desktop(im, plan))
    stage(vm, "pinned-browser", pinned_browser_indicator=True)
    return variations


def readback(vm):
    """Read only the disposable fixture after a clean guest-initiated transition."""
    with appliance(vm, True) as (g, _):
        # D = completed, S = skipped, P = pending. Never read the installation identifier.
        answer = "/home/.ming-first-run/answer"
        require(g.is_file(answer) and g.realpath(answer) == answer and g.filesize(answer) == 35
                and g.pread(answer, 1, 0) == b"D", "missing durable first-run completion")
        path = "/home/mingtester/.config/ming/settings.json"
        require(g.is_file(path) and g.realpath(path) == path and 0 < g.filesize(path) <= 1048576,
                "unexpected test preferences")
        data = json.loads(g.read_file(path))
        dock, oobe = data.get("dock"), data.get("oobe")
        require(isinstance(dock, dict) and dock.get("layout") == "unified"
                and isinstance(oobe, dict) and oobe.get("completed") is True
                and oobe.get("language") == "zh-CN" and bool(oobe.get("timezone"))
                and oobe.get("care_choice") is False and not oobe.get("account_created"),
                "unexpected first-run or layout readback")
        # Compare only these preferences across boots. Keep raw application IDs
        # inside the verifier, never include them or their hashes in artifacts.
        keys = ("icon_size", "size_mode", "opacity", "pinned", "fullscreen_edge")
        saved = {key: dock[key] for key in keys if key in dock}
        if hasattr(vm, "_layout_snapshot"):
            require(vm._layout_snapshot == saved, "Dock sliders or pin order changed at restart")
        else:
            vm._layout_snapshot = saved
        return dict(layout="unified", oobe_completed=True, durable_completion=True)


def exercise(vm, secret):
    proof = check_vm(vm, "setup-resume")
    require(vm.layout_report.get("offline_skip") is True
            and vm.layout_report.get("unfinished_resumed") is True
            and all(vm.layout_report[key] == value for key, value in proof.items()),
            "missing first-login observations")
    bars = plans(vm)
    wait(vm, "first-desktop", lambda im: desktop(im, bars["classic"]))
    check_entries(vm, bars["classic"])
    image = settings(vm, bars, "classic")
    image = choose(vm, bars, image, "classic", "unified", cancel=True)
    image = choose(vm, bars, image, "classic", "split")
    vm.key("alt+f4")
    wait(vm, "split-desktop", lambda im: desktop(im, bars["split"]))
    check_entries(vm, bars["split"])
    check_app_pins(vm, bars["split"])
    image = settings(vm, bars, "split")
    image = choose(vm, bars, image, "split", "classic")
    choose(vm, bars, image, "classic", "unified")
    vm.key("alt+f4")
    wait(vm, "unified-desktop", lambda im: desktop(im, bars["unified"]))
    check_entries(vm, bars["unified"])
    stage(vm, "restart")
    normal_power(vm, "reboot", plan=bars["unified"])
    stage(vm, "first-readback", first_readback=readback(vm))
    vm.boot("restarted")
    require(check_vm(vm, "restarted") == proof, "candidate changed at restart")
    signin(vm, secret, False)
    require(vm.size == SIZE, "post-reboot display changed")
    wait(vm, "restarted-without-oobe", lambda im: desktop(im, bars["unified"]))
    settings(vm, bars, "unified")
    vm.key("alt+f4")
    wait(vm, "settings-closed", lambda im: desktop(im, bars["unified"]))
    variations = fullscreen(vm, bars["unified"])
    stage(vm, "shutdown", fullscreen_deltas=variations)
    normal_power(vm, "shutdown", plan=bars["unified"])
    stage(vm, "complete", second_readback=readback(vm), dock_preferences_preserved=True, passed=True)
    (vm.out/"passed.txt").write_text("Offline 2 GiB first login, Dock previews, persistence and fullscreen passed.\n")
