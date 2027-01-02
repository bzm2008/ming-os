#!/usr/bin/env python3
"""Test the packaged launcher with real QEMU USB input and monitor screenshots."""
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time

from PIL import Image, ImageChops, ImageStat

BASE = Path('/tmp/ming-port')
PROOF = BASE / 'proof'
SERIAL = PROOF / 'guest-serial.log'
SOCKET = PROOF / 'guest.sock'


def require(ok, detail):
    if not ok:
        raise RuntimeError(detail)


def call(stream, command, **arguments):
    stream.write((json.dumps(dict(execute=command, arguments=arguments)) + '\n').encode())
    stream.flush()
    while True:
        line = stream.readline()
        if not line and command == 'quit':
            return  # Some QEMU versions close the monitor before replying.
        reply = json.loads(line)
        require('error' not in reply, reply)
        if 'return' in reply:
            return reply['return']


def screen(stream, title):
    capture = PROOF / 'guest.ppm'
    call(stream, 'screendump', filename=str(capture))
    with Image.open(capture) as image:
        picture = image.convert('RGB')
        picture.save(PROOF / f'guest-{title}.png')
    capture.unlink()
    return picture


def wait_for(vm, stream, marker, timeout):
    start = time.monotonic()
    next_shot = start + 20
    while time.monotonic() - start < timeout:
        log = SERIAL.read_text(errors='replace')
        require(vm.poll() is None and 'MING_GUEST_FAILURE=' not in log and
                'Kernel panic' not in log, 'Guest failed before ' + marker)
        if marker in log:
            print(marker, round(time.monotonic() - start, 1), 'seconds', flush=True)
            return log
        if time.monotonic() >= next_shot:
            screen(stream, 'progress')
            next_shot += 30
            print('Waiting for', marker, log[-750:], flush=True)
        time.sleep(1)
    raise TimeoutError(marker)


def move(stream, size, point):
    events = [{'type': 'abs', 'data': {'axis': axis, 'value': round(32767 * coordinate / (n - 1))}}
              for axis, coordinate, n in zip(('x', 'y'), point, size)]
    call(stream, 'input-send-event', events=events)


def click(stream, size):
    move(stream, size, (74, 65))
    time.sleep(.25)
    for down in (True, False):
        call(stream, 'input-send-event', events=[{'type': 'btn', 'data': {'button': 'left', 'down': down}}])
        time.sleep(.15)
    move(stream, size, (size[0] - 40, size[1] // 2))


def home_labels(text):
    # These occur in the populated home view, never in the loading sidebar.
    return sorted(set(re.findall('主文件夹可用|管理空间|所有文件|暂无最近文件|查看全部|新建文件夹|安装包',
                                 re.sub(r'\s+', '', text))))


def read_files(image):
    # GTK titles alone do not prove the Chinese file-manager content painted.
    target = PROOF / 'guest-ocr.png'
    image.resize(tuple(value * 2 for value in image.size)).save(target)
    text = subprocess.check_output(['tesseract', str(target), 'stdout', '-l', 'chi_sim', '--psm', '11'],
                                   env=dict(os.environ, OMP_THREAD_LIMIT='2'), timeout=75).decode()
    target.unlink()
    (PROOF / 'guest-ocr.txt').write_text(text)
    return home_labels(text)


def verify(vm, stream, build):
    require('QMP' in json.loads(stream.readline()), 'No QMP greeting')
    call(stream, 'qmp_capabilities')
    media = [device['inserted'] for device in call(stream, 'query-block') if 'inserted' in device]
    drives = [item for item in media if not item['file'].endswith('.fd')]
    require(len(drives) == 1 and drives[0]['drv'] == 'raw' and drives[0]['ro'] and
            Path(drives[0]['file']).name == 'desktop.squashfs', 'Unexpected QEMU drives')
    log = wait_for(vm, stream, 'MING_GUEST_DESKTOP=ready', 240)
    cpu = {'loong64': 'loongarch64', 'arm64': 'aarch64'}[build['architecture']]
    for marker in ('MING_GUEST_CPU=' + cpu, 'MING_GUEST_KERNEL=' + build['kernel'], build['source_commit'],
                   'MING_GUEST_ROOT=readonly-squashfs+tmpfs', 'MING_GUEST_XORG=ready',
                   'MING_GUEST_UID=1000', 'MING_GUEST_WM=', 'MING_GUEST_XAUTH=cookie-required',
                   'Noto Sans CJK SC', 'QEMU USB Keyboard', 'QEMU USB Tablet'):
        require(marker in log, 'Missing guest evidence ' + marker)
    time.sleep(7)
    desktop = screen(stream, 'desktop')
    require(desktop.width >= 800 and desktop.height >= 600, 'Display too small')
    require('MING_GUEST_FILES=open' not in SERIAL.read_text(errors='replace'), 'Unexpected open window')
    click(stream, desktop.size)
    wait_for(vm, stream, 'MING_GUEST_FILES=open', 100)
    start = time.monotonic()
    matches, observations = [], []
    for _ in range(5):
        time.sleep(7)
        files = screen(stream, 'files')
        elapsed = round(time.monotonic() - start, 2)
        matches = read_files(files)
        observations.append(dict(seconds_since_window=elapsed, home_labels=matches))
        (PROOF / 'guest-files-observations.json').write_text(
            json.dumps(observations, ensure_ascii=False, indent=2) + '\n')
        if len(matches) >= 2:
            break
    keys = [{'type': 'qcode', 'data': key} for key in ('alt', 'f4')]
    call(stream, 'send-key', keys=keys, **{'hold-time': 110})
    log = wait_for(vm, stream, 'MING_GUEST_FILES=closed', 40)
    require('keybind <Alt>F4 (window.close) -> ok' in log, 'WM did not process keyboard close')
    time.sleep(3)
    restored = screen(stream, 'restored')

    def change(a, b):
        return round(sum(ImageStat.Stat(ImageChops.difference(a, b)).mean) / 3, 2)
    opened = change(desktop, files)
    closed = change(desktop, restored)
    result = dict(build, cpu=cpu, firmware_bundled=False, graphics=list(files.size),
                  network=False, root='readonly-squashfs+tmpfs', session_uid=1000,
                  xauthority_required=True, font='Noto Sans CJK SC',
                  interaction=['USB tablet click (74,65)', 'USB keyboard Alt+F4'],
                  ocr=matches, files_difference=opened, restored_difference=closed)
    (PROOF / 'guest-result.json').write_text(json.dumps(result, indent=2, ensure_ascii=False) + '\n')
    require(opened > 5 and closed < opened / 2, 'No significant Files window transition')
    require(len(matches) >= 2, 'Files did not render the populated Chinese home view')


def main():
    require(os.getuid() != 0 and Path('/.dockerenv').is_file() and os.getenv('GITHUB_ACTIONS') == 'true'
            and os.getenv('RUNNER_ENVIRONMENT') == 'github-hosted', 'Requires disposable, unprivileged CI')
    build = json.loads((PROOF / 'guest-build.json').read_bytes())
    path = Path(sys.argv[1])
    require(path == BASE / ('ming-os-27.0.0-rc.1-' + build['architecture'] + '-qemu-preview') and
            build['version'] == '27.0.0-rc.1' and build['source_commit'] == os.environ['GITHUB_SHA'] and not SOCKET.exists(), 'Unexpected VM')
    with SERIAL.open('xb') as serial, (PROOF / 'guest-qemu.log').open('xb') as errors, \
            socket.socket(socket.AF_UNIX) as sock:
        vm = subprocess.Popen([str(path / 'run'), '--qa'], stdin=subprocess.DEVNULL, stdout=serial, stderr=errors)
        try:
            for _ in range(150):
                if SOCKET.exists() or vm.poll() is not None:
                    break
                time.sleep(.1)
            sock.settimeout(25)
            sock.connect(str(SOCKET))
            with sock.makefile('rwb') as stream:
                try:
                    verify(vm, stream, build)
                    call(stream, 'quit')
                    require(vm.wait(timeout=20) == 0, 'Unclean emulator exit')
                    (PROOF / 'guest-exit.txt').write_text('QMP quit, QEMU exit status 0\n')
                except Exception:
                    if vm.poll() is None:
                        screen(stream, 'failure')
                    raise
        finally:
            if vm.poll() is None:
                vm.terminate()
                vm.wait(timeout=20)
            if SOCKET.is_socket():
                SOCKET.unlink()
            print(SERIAL.read_text(errors='replace')[-5000:], errors.name, flush=True)
            print(Path(errors.name).read_text(errors='replace')[-2500:], flush=True)


if __name__ == '__main__':
    main()
