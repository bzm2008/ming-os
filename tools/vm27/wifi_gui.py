"""Click the encrypted lab SSID in the installed Ming Settings app via QMP."""
import json
from pathlib import Path
import re
import secrets
import tempfile
import time

from PIL import Image, ImageOps

from run import normal_power, signin
from update_fixture import require
from update_gui import center, color, ocr
from wifi_fixture import check_vm, inspect, prepare
from wifi_guest import ADDRESS, SSID


def wait_marker(vm, pattern, timeout):
    deadline = time.monotonic()+timeout
    while time.monotonic() < deadline:
        vm.alive()
        data = (vm.work/'wifi-local.serial').read_text(errors='replace')
        failure = re.search(r'MING_QA_WIFI:failed-(identity|radios|ap|visibility|association)\b', data)
        require(not failure, 'guest Wi-Fi fixture failed at '+failure[1] if failure else '')
        match = re.search('MING_QA_WIFI:'+pattern+r'\s', data)
        if match:
            return match.groups()
        time.sleep(1)
    raise RuntimeError('missing isolated Wi-Fi guest status')


def bounds(origin, left, top, right, bottom):
    x, y = origin
    return x+left, y+top, x+right, y+bottom


def find_settings(vm):
    vm.click(852, 746)
    vm.wait('wifi-settings', '网络与蓝牙|显示与亮度|硬件与诊断|系统还原|声音与音频', 35, 1)
    time.sleep(.6)
    with Image.open(vm.capture('wifi-settings')) as im:
        logo, n = color(im, (0, 0, 220, 140), (83, 108, 124), tolerance=0)
        require(im.size == (1280, 800) and 675 <= n <= 920 and 31 <= logo[2]-logo[0] <= 35
                and 31 <= logo[3]-logo[1] <= 35, 'unrecognized Settings window')
        origin = logo[0]-22, logo[1]-21
    vm.click(origin[0]+102, origin[1]+269)
    return origin


def is_lab_row(im, row):
    title = ocr(im, bounds(row, -6, -29, 157, -1), 'eng', 7, 4)
    if title.lower() != SSID.lower().replace(' ', ''):
        return False
    security = ocr(im, bounds(row, 55, 3, 208, 34), 'eng', 7, 4)
    return 'WPA2' in security.upper()


def open_lab_row(vm, origin):
    deadline = time.monotonic()+35
    while time.monotonic() < deadline:
        time.sleep(1)
        with Image.open(vm.capture('wifi-list')) as im:
            icon, n = color(im, bounds(origin, 269, 201, 355, 298), (17, 132, 101))
            toggle, pixels = color(im, bounds(origin, 956, 201, 1100, 298), (17, 132, 101))
            if not (1950 < n < 2800 and 1700 < pixels < 2700):
                continue
            # Reference the radio header so a shifted window does not change
            # which row is clicked. Click the SSID itself, not the info icon.
            row = icon[0]+18, center(icon)[1]+150
            if is_lab_row(im, row):
                vm.click(row[0]+44, row[1]-13)
                return row, toggle[2]
    raise RuntimeError('the single WPA2 lab SSID did not appear in Settings')


def empty_editor(vm, row, right):
    time.sleep(1)
    with Image.open(vm.capture('wifi-prompt')) as im:
        button, n = color(im, (right-187, row[1]+30, right-67, row[1]+127), (8, 115, 88))
        require(3000 < n < 4600 and 78 <= button[2]-button[0] <= 86 and 46 <= button[3]-button[1] <= 58,
                'inline Wi-Fi submit button missing')
        x, y = center(button)
        require(60 <= y-row[1] <= 85 and is_lab_row(im, row), 'unexpected editor target')
        # Require both the visible placeholder and empty space in the entry.
        region = (row[0]+14, y-14, row[0]+179, y+14)
        placeholder = ocr(im, region, 'chi_sim', 7, 4)
        if '密码' not in placeholder:
            placeholder = ocr(im, region, 'chi_sim', 6, 3)
        _, white = color(im, (x-420, y-11, x-150, y+11), (255, 255, 255))
        require('密码' in placeholder and re.search('输入|无线|网络', placeholder) and white > 5800,
                'missing empty password entry for the selected network')
    return (x-300, y), (x, y)


def connected_row(vm, row, right):
    # Association and DHCP have already been verified. Settings clears the
    # editor before submission. Export only the header and first network row.
    deadline = time.monotonic()+35
    while time.monotonic() < deadline:
        time.sleep(1.5)
        path = vm.work/'wifi-observe.ppm'
        vm.call('screendump', filename=str(path))
        with Image.open(path) as im:
            safe = im.crop((0, 0, 1280, row[1]+36))
        safe.save(vm.out/'wifi-connected.png')
        if not is_lab_row(safe, row):
            continue
        label = safe.crop((right-46, row[1]-14, right+12, row[1]+14))
        label = ImageOps.autocontrast(label.convert('L'))
        for mode in (7, 13, 6):
            if '已连接' in ocr(label, (0, 0, *label.size), 'chi_sim', mode, 5):
                return
    raise RuntimeError('Settings did not show the selected AP as connected')


def private_frames(vm, operation, *args):
    out = vm.out
    with tempfile.TemporaryDirectory(dir=vm.work) as temp:
        vm.out = Path(temp)
        try:
            operation(vm, *args)
        finally:
            vm.out = out


def exercise(vm, secret):
    check_vm(vm, 'installed')
    stages = []
    started = time.monotonic()

    def stage(name):
        print('Wi-Fi GUI', name, flush=True)
        stages.append(dict(stage=name, seconds=round(time.monotonic()-started, 2)))
        (vm.out/'wifi-stages.json').write_text(json.dumps(stages, indent=2))

    stage('first-shutdown')
    private_frames(vm, normal_power, 'shutdown')
    stage('offline-fixture')
    # A single random key for this one disposable AP, independent from login.
    passphrase = ''.join(secrets.choice('0123456789') for _ in range(24))
    prepare(vm, passphrase)
    stage('isolated-boot')
    vm.boot('wifi-local')
    check_vm(vm, 'wifi-local')
    wait_marker(vm, 'ready', 125)
    stage('second-login')
    private_frames(vm, signin, secret, False)
    stage('settings')
    origin = find_settings(vm)
    stage('select-encrypted-ssid')
    row, right = open_lab_row(vm, origin)
    stage('password-prompt')
    entry, submit = empty_editor(vm, row, right)
    stage('one-gui-submission')
    vm.click(*entry)
    for char in passphrase:
        vm.key(char)
    del passphrase
    vm.click(*submit)
    # No screenshot or retry is permitted while the form may be filled.
    stage('readback')
    station, bssid = wait_marker(vm, r'linked ([a-zA-Z0-9_-]{1,15}) ((?:[a-f0-9]{2}:){5}[a-f0-9]{2})', 80)
    stage('connected-row')
    connected_row(vm, row, right)
    vm.key('alt+f4')
    time.sleep(1.5)
    stage('final-shutdown')
    private_frames(vm, normal_power, 'shutdown')
    stage('settings-events')
    result = inspect(vm, station, bssid)
    result.update(ssid=SSID, security='WPA2', driver='mac80211_hwsim', radios=2,
                  qemu_nic='none', station=station, bssid=bssid, nm_state=100,
                  ap_authorized=True, station_associated=True, dhcp_address=ADDRESS,
                  prompt_visible=True, connected_label=True)
    (vm.out/'wifi-proof.json').write_text(json.dumps(result, indent=2))
    stage('passed')
    (vm.out/'passed.txt').write_text('Settings: WPA2 prompt, single submission, association, DHCP, connected row\n')
