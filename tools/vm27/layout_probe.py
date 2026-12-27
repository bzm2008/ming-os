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
            and build["version"] == "27.0.0-rc.1", "incorrect layout candidate")
    require(phase in ("installed", "restarted") and os.environ.get("CI") == "true"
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
    raise RuntimeError("unverified guest state: " + name)


def near(actual, expected, tolerance=10):
    return max(abs(a-b) for a, b in zip(actual, expected)) <= tolerance


def picker(image, mode):
    """Find the actual 312×48 preview using all six painted app tiles and the M anchor."""
    offset, mark = {"split": (94, 10), "classic": (48, 5), "unified": (91, 48)}[mode]
    area = image.crop((310, 85, 1200, 600))
    diff = ImageChops.difference(area, Image.new("RGB", area.size, TILES[0]))
    r, g, b = diff.split()
    mask = ImageChops.lighter(r, ImageChops.lighter(g, b)).point(lambda n: 255 if n <= 6 else 0)
    pixels = mask.tobytes()
    # Look for the 14-pixel-wide core. Rounded corners are not part of the template.
    for match in re.finditer(b"\xff{13,15}", pixels):
        y, x = divmod(match.start(), area.width)
        x, y = x + 310 - offset, y + 85
        if not 300 < x < 905:
            continue
        if not all(near(image.getpixel((x + offset + 18*i + 7, y)), rgb)
                   for i, rgb in enumerate(TILES)):
            continue
        bounds, count = color(image, (x+offset-3, y-15, x+offset+17, y+16), TILES[0], 6)
        if not 125 <= count <= 212:
            continue
        x, y = bounds[0] - offset, center(bounds)[1] - 24
        if (color(image, (x+mark, y+16, x+mark+16, y+32), (6, 117, 99), 9)[1] >= 85
                and all(near(image.getpixel((x+dx, y+4)), (170, 211, 195), 8)
                        for dx in (16, 295))):
            return x, y
    return None


def radio_points(image, origin, welcome=False):
    """Find three actual label runs immediately under the preview, allowing variable GTK widths."""
    x, y = origin
    cx = x + 156
    # The last label sits in the first half of the third equal-width column.
    # Stop before the right window edge to exclude any dark wallpaper beyond it.
    left, right = (cx-210, cx+210) if welcome else (max(300, cx-456), cx+305)
    top = y + 58
    area = image.crop((left, top, right, top+37))
    # Count dark label ink. The selected green label and blue radio are both retained.
    mask = area.convert("L").point(lambda n: 255 if n < 157 else 0)
    columns = [i for i, hit in enumerate(mask.getprojection()[0]) if hit]
    runs = []
    for i in columns:
        if not runs or i - runs[-1][1] > 25:
            runs.append([i, i])
        runs[-1][1] = i
    points = []
    for start, end in runs:
        if 27 <= end - start <= 112:
            bounds = mask.crop((start, 0, end+1, area.height)).getbbox()
            points.append((left + (start+end)//2, top + center(bounds)[1]))
    require(len(points) == 3 and points[0][0] < cx-80 and points[2][0] > cx+20,
            "did not locate all three radio buttons")
    return dict(zip(MODES, points))


def footer(image):
    bounds, count = color(image, (895, 603, 1120, 685), (8, 115, 88), 5)
    require(count > 2600 and 90 < bounds[2]-bounds[0] < 198 and 34 < bounds[3]-bounds[1] < 65,
            "unexpected first-run footer")
    return center(bounds)


def oobe_page(image, pattern):
    # Test both the heading and notes, not a label elsewhere on the desktop.
    return (color(image, (640, 110, 1110, 591), (255, 255, 255), 5)[1] > 110000
            and re.search(pattern, ocr(image, (655, 158, 1115, 395), mode=6, scale=3), re.I))


def onboarding(vm):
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
        if name == "offline-account":
            require(re.search("跳过|登录", ocr(current, (880, 609, 1118, 684), mode=7, scale=4)),
                    "missing offline skip button")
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
    x, y = origin
    box = (x+161, y+90, min(x+615, 1250), y+176)
    for rgb in ((47, 138, 125), (8, 115, 88), (0, 125, 101)):
        bounds, count = color(image, box, rgb, 10)
        w, h = bounds[2]-bounds[0], bounds[3]-bounds[1]
        if 750 < count and 45 <= w <= 115 and 26 <= h <= 66:
            save = center(bounds)
            return (save[0]-w-8, save[1]), save
    return None


def settings(vm, all_plans, initial):
    plan = all_plans[initial]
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
    vm.click(*radio_points(image, before)[mode])
    move(vm, 645, 25)

    def dirty(im):
        origin = picker(im, mode)
        return origin and actions(im, origin) and dock_visible(im, all_plans[mode])

    prefix = previous + "-to-" + mode + ("-cancel-test" if cancel else "")
    preview = wait(vm, prefix + "-preview", dirty)
    vm.click(*actions(preview, picker(preview, mode))[0 if cancel else 1])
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


def fullscreen(vm, plan):
    """Exercise the real browser F11 path without any guest-side control utility."""
    vm.click(74, 170)
    move(vm, 211, 754)
    vm.wait("layout-private-browser", "搜索网页|常用网站|输入关键词|Scallion|起始页|个人收藏", 65, 2)

    def home(im):
        return color(im, (420, 170, 1240, 674), (17, 106, 82), 6)[1] > 1100

    def visible(im):
        return home(im) and dock_visible(im, plan)

    def hidden(im):
        return (home(im) and color(im, around(plan.start), (130, 214, 212), 9)[1] < 8
                and all(min(ImageStat.Stat(im.crop(box)).mean) > 205 for box in
                        ((5, 744, 29, 795), (1241, 744, 1265, 795), (380, 739, 900, 799))))

    wait(vm, "windowed", visible)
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
        return dict(layout="unified", oobe_completed=True, durable_completion=True)


def exercise(vm, secret):
    proof = check_vm(vm, "installed")
    require(vm.layout_report.get("offline_skip") is True
            and all(vm.layout_report[key] == value for key, value in proof.items()),
            "missing first-login observations")
    bars = plans(vm)
    wait(vm, "first-desktop", lambda im: desktop(im, bars["classic"]))
    image = settings(vm, bars, "classic")
    image = choose(vm, bars, image, "classic", "unified", cancel=True)
    image = choose(vm, bars, image, "classic", "split")
    vm.key("alt+f4")
    wait(vm, "split-desktop", lambda im: desktop(im, bars["split"]))
    check_entries(vm, bars["split"])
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
    stage(vm, "complete", second_readback=readback(vm), passed=True)
    (vm.out/"passed.txt").write_text("Offline 2 GiB first login, Dock previews, persistence and fullscreen passed.\n")
