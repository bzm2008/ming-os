"""User-visible interaction checks on a new, disconnected vm27 CI guest."""
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import time

from PIL import Image, ImageChops, ImageStat

from coordinates import layout, power_tiles
import qinglan_pixels as ql
from run import normal_power
from update_fixture import identity, require
from update_gui import color


SIZE = (1280, 800)
PREFIX = 'interaction-'


def check_vm(vm, phase):
    # Includes the private, single-link /tmp/ming27-*/disposable.qcow2,
    # GITHUB_ACTIONS, CANDIDATE_SHA and the non-release build receipt.
    identity(vm)
    require(os.environ.get('CI') == 'true' and vm.interaction_check is True
            and not any((vm.online_check, vm.usb_check, vm.wifi_check, vm.update_check,
                         vm.metrics, vm.extended, vm.flags))
            and phase in ('installed', 'restarted') and vm.size == SIZE
            and vm.memory == 4096 and vm.firmware == 'bios', 'expected offline interaction job')
    expected = ['qemu-system-x86_64', '-machine', 'q35,accel=kvm', '-cpu', 'host',
                '-m', '4096', '-smp', '4', '-vga', 'std', '-display', 'none',
                '-nic', 'none', '-no-reboot', '-device', 'qemu-xhci', '-device', 'usb-tablet',
                '-qmp', f'unix:{vm.work}/qmp,server=on,wait=off',
                '-drive', f'file={vm.disk},if=virtio,format=qcow2',
                '-serial', f'file:{vm.work}/{phase}.serial', '-boot', 'order=c']
    if vm.observe_display and phase=='restarted':
        expected[-2:-2]=['-smbios','type=1,manufacturer=QEMU,product=MingQADisplay']
    media = json.loads((vm.out/f'{phase}-media.json').read_bytes())
    require(vm.proc.args == expected and media['phase'] == phase
            and media['firmware'] == 'bios' and media['memory_mib'] == 4096
            and media['network'] == 'none' and media['drives'] == [
                dict(name='disposable.qcow2', type='qcow2', readonly=False)],
            'unexpected interaction guest hardware')
    vm.alive()


def observe(vm, name, matches, timeout=12, private=False):
    """Keep the actual matching QEMU frame. Never export an uncertain login."""
    deadline = time.monotonic() + timeout
    path = vm.work/'interaction.ppm'
    while time.monotonic() < deadline:
        time.sleep(.35)
        vm.alive()
        vm.call('screendump', filename=str(path))
        with Image.open(path) as frame:
            if frame.size != SIZE:
                continue
            im = frame.convert('RGB')
        if matches(im):
            im.save(vm.out/(PREFIX + name + '.png'))
            print('Observed', PREFIX + name, flush=True)
            return im
    if not private and path.exists():
        with Image.open(path) as frame:
            frame.save(vm.out/(PREFIX + name + '-timeout.png'))
    raise RuntimeError('missing guest state: ' + name)


def move(vm, x, y):
    require(vm.size == SIZE and 0 < x < 1280 and 0 < y < 800, 'unexpected pointer target')
    events = [dict(type='abs', data=dict(axis=axis, value=round(32767 * pos / limit)))
              for axis, pos, limit in [('x', x, 1279), ('y', y, 799)]]
    vm.call('input-send-event', events=events)
    time.sleep(.21)


def difference(a, b, box):
    delta = ImageChops.difference(a.crop(box), b.crop(box))
    return round(sum(ImageStat.Stat(delta).mean) / 3, 3)


def dock(im):
    # Mint mark, blue Files tab and status glyphs, one per independent surface.
    counts = [color(im, box, rgb)[1] for box, rgb in (
        ((36, 721, 90, 772), (130, 214, 212)),
        ((224, 721, 942, 772), (8, 116, 218)),
        ((986, 721, 1242, 772), (28, 53, 51)))]
    # Same evidence units as the older build: actual blue tab pixels.
    counts[1] = ql.dock_tab(im) or counts[1]
    return counts


def visible(im):
    left, middle, right = dock(im)
    return left > 160 and middle > 75 and right > 95


def blue(im, box):
    return sum(b > 160 and b > r+100 and b > g+20 for r, g, b in im.crop(box).getdata())


def green(im, box):
    return sum(g > 100 and g > r+85 and g > b+15 for r, g, b in im.crop(box).getdata())


def cover(im):
    return (180 < blue(im, (44, 35, 74, 89)) < 660
            and 180 < green(im, (74, 35, 104, 89)) < 760)


def grouped(im):
    if not visible(im) or not cover(im) or green(im, (44, 254, 104, 310)) >= 40:
        return False
    if ql.dock_tab(im):
        return (ql.glyph(im, "files", (60, 62), 21) and ql.glyph(im, "store", (88, 62), 21)
                and ql.glyph(im, "browser", (74, 172), 55))
    return blue(im, (44, 144, 104, 200)) > 1600


def ungrouped(im):
    if ql.dock_tab(im):
        return ql.desktop_icons(im)
    return blue(im, (44, 35, 104, 89)) > 1500 and green(im, (44, 254, 104, 310)) > 1600


def drag_group(vm):
    move(vm, 74, 280)
    button = dict(button='left', down=True)
    vm.call('input-send-event', events=[dict(type='btn', data=button)])
    try:
        # Cross the drag threshold, then leave the live cover unobstructed
        # by the drag image. Wait for the actual preview, not just HOVER_MS.
        for point in ((98, 294), (143, 195), (142, 94), (104, 85), (100, 82)):
            move(vm, *point)
        observe(vm, 'preview', lambda im: cover(im) and (
            ql.glyph(im, "store", (74, 282), 55) if ql.dock_tab(im)
            else green(im, (44, 254, 104, 310)) > 1600))
    finally:
        vm.call('input-send-event', events=[dict(type='btn', data=dict(button='left', down=False))])
    move(vm, 284, 260)
    return observe(vm, 'group', grouped)


def open_group(vm, name):
    vm.click(74, 65)
    move(vm, 284, 260)

    def expanded(im):
        if color(im, (731, 465, 811, 500), (22, 57, 49), 35)[1] <= 35:
            return False
        if ql.dock_tab(im):
            return ql.glyph(im, "files", (523, 392), 51) and ql.glyph(im, "store", (640, 392), 51)
        return blue(im, (490, 360, 556, 425)) > 1150 and green(im, (606, 360, 673, 425)) > 1400

    return observe(vm, name, expanded)


def shutdown(vm, label):
    out = vm.out
    with tempfile.TemporaryDirectory(dir=vm.work) as tmp:
        vm.out = Path(tmp)
        try:
            normal_power(vm, 'shutdown')
        finally:
            vm.out = out
            for suffix in ('events.json', 'timing.json', 'slow.json', 'confirmation.png'):
                path = Path(tmp)/('shutdown-' + suffix)
                if path.is_file():
                    shutil.copyfile(path, out/(PREFIX + label + '-' + suffix))


def submit_once(vm, secret, name):
    # Only after positive identification. Never retry or change credentials.
    try:
        for char in secret:
            vm.key(char)
        vm.key('ret')
    except Exception:
        raise RuntimeError('guest input interrupted') from None
    time.sleep(3)
    return observe(vm, name, grouped, timeout=70, private=True)


def ready_login(vm):
    check_vm(vm, 'installed')
    # Account avatar, submit button, empty-field hint and active outline.
    # Do not take an intermediate greeter animation as the baseline.
    def empty(im):
        return (color(im, (580, 228, 700, 343), (15, 95, 85), 12)[1] > 850
                and color(im, (747, 455, 804, 504), (8, 115, 88), 7)[1] > 900
                and color(im, (525, 468, 628, 495), (132, 148, 146), 20)[1] > 120
                and color(im, (640, 468, 720, 495), (255, 255, 255), 3)[1] > 2080)
    observe(vm, 'first-greeter', empty, timeout=35, private=True)


def second_login(vm, secret):
    # Match the same account card and *empty* focused password field seen on
    # this install's successful first login. Only the caret should blink.
    with Image.open(vm.out/'interaction-first-greeter.png') as frame:
        reference = frame.convert('RGB')
    require(reference.size == SIZE
            and color(reference, (747, 455, 804, 504), (8, 115, 88), 7)[1] > 900,
            'unknown first login card')
    observe(vm, 'greeter', lambda im: (
        difference(reference, im, (430, 185, 850, 598)) < 1
        and difference(reference, im, (528, 462, 724, 500)) < .5), timeout=100, private=True)
    time.sleep(1.5)
    return submit_once(vm, secret, 'group-restarted')


def fullscreen(vm):
    vm.click(74, 170)
    # Leave the pointer within the overlay's vertical band, away from the
    # bottom activation edge and any button. This defeats the 800 ms automatic
    # dismissal, so the Esc check cannot pass by simply waiting it out.
    move(vm, 211, 754)
    home = '搜索网页|常用网站|输入关键词|Scallion|起始页|个人收藏'
    vm.wait(PREFIX+'browser', home, 55, 2)
    time.sleep(2)
    def start_page(im):
        # The green search button from extension/start/start.css appears
        # on both the packaged file: URL and the local extension page.
        return color(im, (420, 170, 1240, 674), (17, 106, 82), 4)[1] > 1200

    plan = layout(vm)
    browser = observe(vm, 'windowed', lambda im:
                      visible(im) and start_page(im) and ql.pinned_browser(im, plan))
    vm.key('f11')
    time.sleep(1.5)

    def filled(im):
        # The local browser start page must extend into the previously
        # reserved strip on both sides and below the Dock.
        return max(dock(im)) < 24 and start_page(im) and all(
            min(ImageStat.Stat(im.crop(box)).mean) > 205
            for box in ((5, 744, 29, 795), (1241, 744, 1265, 795), (380, 784, 900, 799)))

    try:
        full = observe(vm, 'fullscreen', filled)
    except RuntimeError:
        if vm.observe_display:
            # A single controlled comparison to isolate initial focus. This
            # run cannot produce a pass marker for the interaction workflow.
            vm.key('f11')
            time.sleep(2)
            vm.click(488,216)
            time.sleep(2)
            vm.capture(PREFIX+'focused-compare')
            vm.key('f11')
            time.sleep(4)
            vm.capture(PREFIX+'focused-full')
        raise
    vm.key('meta_l+h')
    time.sleep(1.1)
    overlay = observe(vm, 'overlay', lambda im: visible(im) and ql.pinned_browser(im, plan))
    vm.key('esc')
    hidden = observe(vm, 'dismissed', filled)
    # Independently exercise bottom-edge dwell and leave without pressing
    # another key. The pointer never passes over a browser link or Dock icon.
    edge_start = time.monotonic()
    move(vm, 211, 799)
    edge = observe(vm, 'edge', lambda im: visible(im) and ql.pinned_browser(im, plan), timeout=4)
    edge_seen_ms = round((time.monotonic() - edge_start) * 1000)
    leave_start = time.monotonic()
    move(vm, 211, 686)
    away = observe(vm, 'auto-hidden', filled, timeout=5)
    auto_hidden_ms = round((time.monotonic() - leave_start) * 1000)
    deltas = [difference(full, im, (52, 140, 1228, 660)) for im in (overlay, hidden, edge, away)]
    require(max(deltas) < 1.5, 'browser content moved while toggling overlay')
    vm.key('f11')
    restored = observe(vm, 'restored', lambda im: (
        visible(im) and start_page(im)
        and difference(browser, im, (380, 784, 900, 799)) < 3))
    vm.key('meta_l+comma')
    observe(vm, 'minimized', grouped)
    return dict(pinned_browser_indicator=True, dock_pixels={name: dock(image) for name, image in (
        ('windowed', browser), ('fullscreen', full), ('overlay', overlay),
        ('dismissed', hidden), ('edge', edge), ('auto-hidden', away), ('restored', restored))},
        page_deltas=deltas, edge_seen_ms=edge_seen_ms, auto_hidden_ms=auto_hidden_ms)


def empty_lock(im):
    # lock-visual.c paints the mark, brand, large central clock, two white
    # chevrons and hint. Any character or error replaces the chevrons with
    # a light entry. Never send input in that state.
    ink = (19, 60, 56)
    return (color(im, (25, 19, 74, 66), (130, 215, 212), 4)[1] > 100
            and color(im, (72, 26, 165, 64), ink, 12)[1] > 70
            and color(im, (396, 110, 884, 244), ink)[1] > 4100
            and color(im, (508, 672, 772, 701), (255, 255, 255), 35)[1] < 5
            and 15 < color(im, (626, 702, 654, 726), (255, 255, 255), 35)[1] < 105
            and color(im, (530, 730, 750, 756), (255, 255, 255), 35)[1] > 105)


def lock_unlock(vm, secret, label=''):
    vm.click(*layout(vm).start)
    vm.wait(PREFIX+label+'menu', '常用应用|最近使用|全部应用|电源', 15, 1)
    vm.click(*layout(vm).power)
    vm.wait(PREFIX+label+'power', '电源与会话|保存正在编辑|请先保存', 15, 1)
    def can_lock(im):
        buttons = power_tiles(im)
        if "lock" not in buttons or "logout" in buttons:
            return False
        x, y = buttons["lock"]
        return color(im, (x-24,y-26,x+24,y+26), (49,128,111), 4)[1] > 40
    observe(vm, label+'lock-action', can_lock)
    with Image.open(vm.capture(label+"lock-verified-target")) as im:
        require(can_lock(im), "lock menu changed before request")
        vm.click(*power_tiles(im)["lock"])
    time.sleep(1)
    observe(vm, label+'locked', empty_lock, timeout=20)
    submit_once(vm, secret, label+'unlocked')
    open_group(vm, label+'interactive-again')
    vm.key('esc')
    observe(vm, label+'final-desktop', grouped)


def exercise(vm, secret):
    check_vm(vm, 'installed')
    require(re.fullmatch('[abcdefghjkmnpqrstuvwx23456789]{20}', secret),
            'expected disposable installer login')
    stage_log = []
    start = time.monotonic()

    def stage(name, **result):
        print('Interaction GUI', name, flush=True)
        stage_log.append(dict(stage=name, seconds=round(time.monotonic()-start, 2), **result))
        (vm.out/'interaction-stages.json').write_text(json.dumps(stage_log, indent=2))

    stage('desktop')
    observe(vm, 'before', lambda im: visible(im) and ungrouped(im))
    group = drag_group(vm)
    folder = open_group(vm, 'expanded')
    vm.click(523, 393)
    vm.wait(PREFIX+'files', '最近使用|管理空间|所有文件', 35, 1)
    vm.key('alt+f4')
    observe(vm, 'after-files', grouped)
    stage('group-launched-files')
    lock_unlock(vm, secret, 'first-')
    stage('first-unlock')
    shutdown(vm, 'first-shutdown')
    if vm.observe_display:
        import observe_display
        observe_display.prepare(vm)
    vm.boot('restarted')
    check_vm(vm, 'restarted')
    restarted = second_login(vm, secret)
    reopened = open_group(vm, 'reopened')
    cover_delta = difference(group, restarted, (47, 39, 100, 86))
    folder_delta = difference(folder, reopened, (456, 300, 824, 500))
    require(cover_delta < 6 and folder_delta < 3, 'folder changed across cold boot')
    vm.key('esc')
    observe(vm, 'persisted', grouped)
    stage('group-persisted', cover_delta=cover_delta, folder_delta=folder_delta)
    if vm.observe_display:
        try:
            stage('fullscreen-complete', **fullscreen(vm))
        finally:
            observe_display.collect(vm)
        stage('diagnostic-only')
        return
    stage('fullscreen-complete', **fullscreen(vm))
    check_vm(vm, 'restarted')
    lock_unlock(vm, secret)
    stage('unlock-complete')
    shutdown(vm, 'final-shutdown')
    stage('passed')
    (vm.out/'passed.txt').write_text(
        'Desktop group drag, Files from group, cold boot persistence, browser F11, '
        'Super+H, Esc, F11 restore, session lock, single unlock and group reopen\n')
