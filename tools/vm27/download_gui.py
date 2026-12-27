"""Installed Beta 2, Firefox loopback download -> Ming Files -> Polkit -> disk."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

import download_gui_guest as guest
import performance_beta2 as perf
import run
from update_fixture import appliance, require
from update_gui import auth_bar, center, color, ocr


PROGRAM = '/usr/lib/ming-os/download-qa.py'
ENTRY = '/etc/xdg/autostart/ming-qa-download.desktop'
README = '/usr/share/doc/mingcheck/README'
PAYLOAD = b'Ming OS Beta 2 disposable browser download verification.\n'
DESTINATIONS = tuple('/home/mingtester/' + folder + '/' + guest.FILENAME
                     for folder in ('Downloads', '下载'))


def digest(data):
    return hashlib.sha256(data).hexdigest()


def installed_records(g):
    return [record.splitlines() for record in g.read_file('/var/lib/dpkg/status').split(b'\n\n')
            if record.startswith(b'Package: mingcheck\n')]


def prepare(vm):
    source = Path(__file__).parent
    tree = vm.work / 'package'
    (tree / 'DEBIAN').mkdir(parents=True)
    (tree / 'DEBIAN/control').write_text(
        'Package: mingcheck\nVersion: 1.0\nArchitecture: all\n'
        'Maintainer: Ming QA <qa@example.invalid>\nDescription: Ming download verification\n')
    doc = tree / README.lstrip('/')
    doc.parent.mkdir(parents=True)
    doc.write_bytes(PAYLOAD)
    archive = vm.work / 'download.deb'
    subprocess.run(['dpkg-deb', '--root-owner-group', '--build', tree, archive], check=True,
                   timeout=15, env=dict(os.environ, SOURCE_DATE_EPOCH='1700000000'))
    deb = archive.read_bytes()
    files = {
        guest.GUARD: (source / 'performance_agent.py').read_bytes(),
        PROGRAM: (source / 'download_gui_guest.py').read_bytes(),
        ENTRY: ('[Desktop Entry]\nType=Application\nOnlyShowIn=Ming;\n'
                'Name=Ming QA loopback download\nExec=/usr/bin/python3 -IB ' + PROGRAM + '\n').encode(),
        guest.SOURCE: deb,
    }
    # The ISO is untouched. Add a user-session HTTP fixture to the stopped
    # disposable installation. The home volume stays read-only in guestfs.
    with appliance(vm, False) as (g, _):
        require(not installed_records(g) and g.realpath('/home/mingtester/.cache') == '/home/mingtester/.cache'
                and all(not g.exists(p) and not g.is_symlink(p)
                        for p in (*files, README, guest.RECEIPT, *DESTINATIONS)),
                'expected a clean account and no existing fixture')
        for path, data in files.items():
            g.write(path, data)
            g.chmod(0o644, path)
    return deb


def inspect(vm, deb, summary):
    def exact(path, data):
        require(g.is_file(path) and g.realpath(path) == path and g.filesize(path) == len(data),
                'missing or unexpected fixture file')
        actual = g.read_file(path)
        require(actual == data, 'fixture content mismatch')
        return digest(actual)

    with appliance(vm, True) as (g, _):
        exact(guest.RECEIPT, b'firefox-loopback-get\n')
        summary['firefox_loopback_get'] = True
        found = [p for p in DESTINATIONS if g.is_file(p)]
        require(len(found) == 1, 'missing or ambiguous download')
        summary['download_path'] = found[0]
        summary['download_sha256'] = exact(found[0], deb)
        summary['installed_payload_sha256'] = exact(README, PAYLOAD)
        rows = installed_records(g)
        require(len(rows) == 1 and {b'Status: install ok installed', b'Version: 1.0',
                                   b'Architecture: all'} <= set(rows[0]), 'expected installed package')
        summary['dpkg'] = dict(package='mingcheck', version='1.0', architecture='all',
                               status='install ok installed')


def matches(im, box, known):
    # Reference crops from the same Beta 2 ISO's independent USB flow.
    # No cursor, variable path, time, staged filename or filled field.
    return digest(im.crop(box).tobytes()) == known


def download(vm):
    desktop = perf.frame(vm).crop((48, 43, 98, 78))
    end = time.monotonic() + 110
    while time.monotonic() < end:
        time.sleep(1)
        im = perf.frame(vm)
        button, n = color(im, (0, 140, 1280, 711), guest.BUTTON, 3)
        if (11000 < n < 25000 and 238 <= button[2]-button[0] <= 303
                and 62 <= button[3]-button[1] <= 83):
            break
    else:
        im.save(vm.out / 'download-page.png')
        raise RuntimeError('no local browser download page')
    # Require the rendered link to remain in place after the first paint.
    time.sleep(1)
    im = perf.frame(vm)
    im.save(vm.out / 'download-page.png')
    require(color(im, button, guest.BUTTON, 3)[1] > 11000, 'unsettled download link')
    vm.click(*center(button))
    time.sleep(3)
    vm.capture('download-browser')
    time.sleep(3)
    vm.key('esc')  # close the Firefox downloads panel
    vm.key('alt+f4')
    end = time.monotonic() + 20
    while time.monotonic() < end:
        time.sleep(.7)
        im = perf.frame(vm)
        if perf.visible(im) and perf.change(desktop, im.crop((48, 43, 98, 78))) < 4:
            return
    raise RuntimeError('desktop did not return after the browser download')


def open_file(vm):
    vm.click(74, 65)
    vm.wait('download-files', perf.LABELS['files'], 30, 1)
    time.sleep(.8)
    im = perf.frame(vm)
    im.save(vm.out / 'download-files.png')
    # Locate 下载 in the Files sidebar and the mingcheck row in list mode.
    for dy in (0, 38):
        if matches(im, (166, 345+dy, 234, 386+dy),
                   '948d492485760d7df6a22043df72ef2193a23d1157a5428894f44fc598baa5b6'):
            break
    else:
        raise RuntimeError('expected Downloads sidebar label')
    vm.click(211, 365+dy)
    end = time.monotonic() + 22
    while time.monotonic() < end:
        time.sleep(1)
        im = perf.frame(vm)
        label = (382, 208+dy, 450, 242+dy)
        kind = (931, 208+dy, 1042, 239+dy)
        if ((matches(im, label, 'a7379fdbb8a9c68cd9d4c28277bcff20a3df3237bec7ea732b98e17338a17d3f')
             or 'mingcheck' in ocr(im, (380, 209+dy, 553, 240+dy), 'eng', 7, 4).lower())
                and (matches(im, kind, 'eca27c4a6b897148d66386292a2cd72e6aba5555105264533dc8c7b9bb23e04c')
                     or 'debian' in ocr(im, kind, 'eng', 7, 4).lower())):
            im.save(vm.out / 'download-folder.png')
            vm.click(422, 224+dy)
            vm.key('ret')
            return
    im.save(vm.out / 'download-folder.png')
    raise RuntimeError('missing downloaded Debian package row')


def confirm_local_prompt(vm,bar):
    """Verify only before any input. The mouse and caret must not obscure the check."""
    left,_,right,_=bar
    vm.call("input-send-event",events=[
        {"type":"abs","data":{"axis":axis,"value":512}} for axis in ("x","y")])
    deadline=time.monotonic()+6
    evidence={}
    while time.monotonic()<deadline:
        time.sleep(.32)
        active=perf.frame(vm)
        evidence = dict(
            focused=auth_bar(active,focused=True)==bar,
            agent=matches(active, (left+308,288,left+465,310),
                          'bc899cbc986639e16b994240f81abf64c601cb79d63ee605ec28cbe1c328f79c'),
            owner=matches(active,(left+69,318,left+147,345),
                          '3c0e5eb7995add2c3ea864ea1d5675e5cde1a4b45b6cbe0be970a2a5c0c4c80b'),
            empty=color(active,(left+80,357,right-31,386),(255,255,255))[1] >= (right-left-111)*29-50,
        )
        if all(evidence.values()):
            return
    raise RuntimeError("Local authorization withheld: "+",".join(k for k,v in evidence.items() if not v))


def authorize(vm, secret):
    vm.wait('download-review', '授权并安装|请确认软件来源|本地安装包', 30, 1)
    time.sleep(.9)
    im = perf.frame(vm)
    im.save(vm.out / 'download-review.png')
    # Check 安装 mingcheck, version, source warning and 授权并安装 together.
    for dy in (0, 38):
        if (matches(im, (467, 179+dy, 690, 240+dy),
                    '0371a0833fddfd6c0c9d24ce66fca9ed2133a9cfc6495f6bc0cd1a1dcc9b8e82')
                and matches(im, (405, 420+dy, 567, 450+dy),
                            'ad2da5e1edcb99ce19319b683bc62a58d0ef068203bacf8aaf6304b9fee30c5b')
                and matches(im, (760, 548+dy, 872, 586+dy),
                            '17ff347deee4521988307aeade5f116d49a9f6eba0808722d4264eb18f41a324')):
            break
    else:
        raise RuntimeError('missing expected local package review')
    vm.click(821, 568+dy)
    vm.wait('download-auth', '需要授权|超级用户|身份[：:]|密码[：:]|Authentication|Password', 35, 1)
    time.sleep(.8)
    im = perf.frame(vm)
    bar = auth_bar(im)
    require(bar and 695 < bar[2]-bar[0] < 860, 'missing centered lxpolkit')
    left, _, right, _ = bar
    # lxpolkit resizes horizontally with the random staging name. Anchor
    # "ming-package-installer" and "mingtester" to the title bar's left edge.
    require(matches(im, (left+308, 288, left+465, 310),
                    'bc899cbc986639e16b994240f81abf64c601cb79d63ee605ec28cbe1c328f79c')
            and matches(im, (left+69, 318, left+147, 345),
                        '3c0e5eb7995add2c3ea864ea1d5675e5cde1a4b45b6cbe0be970a2a5c0c4c80b')
            and color(im, (left+80, 357, right-31, 386), (255, 255, 255))[1]
            >= (right-left-111)*29-50, 'unexpected command, account or nonempty prompt')
    im.save(vm.out / 'download-auth.png')
    vm.click(644, 365)
    confirm_local_prompt(vm,bar)
    try:
        for char in secret:
            vm.key(char)
        vm.click(right-51, 441)
    except Exception:
        raise RuntimeError('one-shot disposable authorization interrupted') from None
    return dy


def result(vm, dy):
    # Never export a full-screen image after submitting the disposable input.
    end = time.monotonic() + 105
    while time.monotonic() < end:
        time.sleep(2)
        im = perf.frame(vm)
        if auth_bar(im):
            continue
        strip = im.crop((280, 478+dy, 855, 655+dy))
        strip.save(vm.out / 'download-footer.png')
        if matches(strip, (107, 29, 198, 59),
                   '72ed8c50b821385e2b4fa7e2cbc471b1175fdf1e23f5b2e3db310bcdb72b22cc'):
            return True
        text = ocr(strip, (0, 0, *strip.size), 'chi_sim', 11, 3)
        if '软件已安装' in text:
            return True
        if '重试安装' in text or '授权未完成' in text:
            return False
    return False


def power_off(vm):
    require(not auth_bar(perf.frame(vm)), 'authorization dialog did not dismiss')
    out = vm.out
    with tempfile.TemporaryDirectory(dir=vm.work) as scratch:
        vm.out = Path(scratch)
        try:
            run.normal_power(vm, 'shutdown')
            for name in ('shutdown-events.json', 'shutdown-timing.json'):
                (out / name).write_bytes((vm.out / name).read_bytes())
        finally:
            vm.out = out


def exercise(vm, secret):
    build = perf.check_vm(vm, 'installed')
    require(vm.performance_check == 'short' and perf.visible(perf.frame(vm))
            and re.fullmatch('[abcdefghjkmnpqrstuvwx23456789]{20}', secret),
            'expected fresh disposable desktop')
    summary = dict(schema=1, passed=False, source_commit=build['source_commit'],
                   iso_sha256=build['iso_sha256'], build_id=build['build_id'],
                   network='none', source='HTTP 127.0.0.1', browser='ming-firefox (Firefox ESR)',
                   fixture='one README, no maintainer scripts', filename=guest.FILENAME,
                   expected_payload_sha256=digest(PAYLOAD), stages=[])

    def stage(name):
        print('Download GUI', name, flush=True)
        summary['stages'].append(name)

    try:
        stage('initial-shutdown')
        summary['initial_shutdown'] = perf.shutdown(vm)
        stage('offline-fixture')
        deb = prepare(vm)
        summary.update(deb_bytes=len(deb), deb_sha256=digest(deb))
        vm.boot('performance')
        perf.check_vm(vm, 'performance')
        stage('second-login')
        perf.login(vm, secret)
        stage('firefox-download')
        download(vm)
        stage('files-open')
        open_file(vm)
        stage('review-and-polkit')
        dy = authorize(vm, secret)
        del secret
        stage('submitted-once')
        summary['gui_installed'] = result(vm, dy)
        perf.check_vm(vm, 'performance')
        stage('final-shutdown')
        power_off(vm)
        stage('read-only-verification')
        inspect(vm, deb, summary)
        require(summary['gui_installed'], 'missing successful installer feedback')
        summary['passed'] = True
        stage('verified')
    finally:
        (vm.out / 'download.json').write_text(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == '__main__':
    require(os.environ.get('GITHUB_ACTIONS') == os.environ.get('CI') == 'true'
            and len(sys.argv) == 3, 'disconnected disposable CI guest only')
    # Reuse the common guarded install, fresh login, disk-only boot and QMP
    # shutdown checks. Skip optional journal diagnostics on slow transitions.
    import slow_power
    slow_power.collect = lambda vm, action: {'diagnostic_skipped': True}
    sys.argv.extend(['bios', '--memory', '2048', '--performance-check', 'short'])
    perf.exercise = exercise
    run.main()
