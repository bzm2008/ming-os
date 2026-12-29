"""Install the pinned release, then run the shipped player in a new, offline login."""
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tarfile
import tempfile
from time import monotonic, sleep

from PIL import Image

from ab_guest import painted
from ab_probe import bound, ci_only, save
import listening_guest as guest
from owner_probe import login
import run
from skylight_probe import pin as release_pin
import tinglan_guest as native
from tinglan_probe import installed, SOURCE
from update_fixture import appliance, require
from workspace_probe import read, verify_oobe

HERE = Path(__file__).resolve().parent
LAB = HERE.parent / 'qa/listen-vm27'
PIN = LAB / 'request'
MANIFEST = 'fbe7ea1a942b0d01ea113ca41b526d36967490db7ec8f3e86df29ad1146d7c30'
ENTRY = '/etc/xdg/autostart/ming-qa-listening.desktop'
UNIT = '/etc/systemd/system/ming-qa-listening.service'
LINK = '/etc/systemd/system/multi-user.target.wants/ming-qa-listening.service'
FRAMES = {'local': ('library', 'dark', 'large-text', 'narrow'),
          'providers': ('index-only', 'mixed', 'narrow-dark-200', 'sources-dark-200')}
CYCLES = ('first', 'warm', 'play', 'retained')
FLAGS = ('session', 'installed', 'desktop', 'local', 'providers')
SAFE_REASONS = ('wrong music package', 'unexpected executable module set', 'installed product digest',
                'packaged source digest', 'source changed', 'incomplete source', 'unexpected source member',
                'unexpected source path', 'unexpected launch fields', 'unexpected guest fields',
                'unexpected UI sequence', 'invalid synthetic application frame', 'missing or invalid bounded result',
                'unexpected QA destination', 'incomplete')


def sha(data):
    return hashlib.sha256(data).hexdigest()


def pin(text, build):
    media = release_pin(text, build)
    require(media['source_commit'] == guest.COMMIT, 'unexpected release source')
    return media


def manifest():
    data = (LAB / 'manifest.json').read_bytes()
    require(sha(data) == MANIFEST, 'unreviewed product manifest')
    return json.loads(data)


def packaged_tests(archive, expected):
    # Read regular members only. Never unpack a guest-controlled tree onto the host.
    files, payload = set(), {}
    with tarfile.open(fileobj=io.BytesIO(archive), mode='r|xz') as tar:
        for count, item in enumerate(tar):
            require(count < 128 and item.name.startswith('source') and '..' not in item.name.split('/')
                    and item.name == str(Path(item.name)), 'unexpected source path')
            if item.isdir():
                continue
            name = item.name[len('source/'):]
            require(item.isfile() and item.name.startswith('source/') and 0 < item.size <= 512 * 1024
                    and name not in files and name in set(expected) | {'BUILDING', 'ming/.gitignore'},
                    'unexpected source member')
            files.add(name)
            if name in expected:
                data = tar.extractfile(item).read()
                require(sha(data) == expected[name], 'packaged source digest')
                if name in {'ming/test/' + t for t in guest.TESTS}:
                    payload[Path(name).name] = data
    require(set(expected) <= files and set(payload) == set(guest.TESTS), 'incomplete source')
    return payload


def inventory(vm, g):
    verify_oobe(g)
    require(installed(g, 'ming-music', guest.VERSION, 'all') and g.is_file(str(native.RUNTIME))
            and not g.exists(str(native.APP / 'test')) and not g.is_symlink(str(native.APP / 'test')),
            'wrong music package')
    hashes = manifest()
    source = hashes['source']
    archive = read(g, SOURCE, 4 * 1024**2)
    tests = packaged_tests(archive, source)
    digest = sha(archive)
    require(vm.report.setdefault('source_tar_sha256', digest) == digest, 'source changed')
    products = {key[5:]: value for key, value in source.items() if key.startswith('ming/')
                and not key.startswith('ming/test/')}
    products.update(hashes['core'])
    modules = {name for name in products if name.endswith(('.mjs', '.cjs'))}
    require({name.lstrip('/') for name in g.find(str(native.APP)) if name.endswith(('.mjs', '.cjs'))} == modules,
            'unexpected executable module set')
    files = {str(native.APP / key): value for key, value in products.items()}
    files.update({str(native.LAUNCHER): hashes['launcher'], str(native.DESKTOP): products['ming-music.desktop'],
                  '/usr/share/icons/hicolor/scalable/apps/ming-music.svg': products['ming-music.svg']})
    for path, expected in files.items():
        vm.report['checking'] = path
        stat = g.statns(path)
        require(stat['st_uid'] == 0 and not stat['st_mode'] & 0o022 and sha(read(g, path, 512*1024)) == expected,
                'installed product digest')
    del vm.report['checking']
    vm.report.update(modules_verified=len(modules), tests_verified=len(tests), package='ming-music',
                     package_version=guest.VERSION, manifest_sha256=MANIFEST)
    return tests


def prepare(vm):
    require(ci_only(), 'disconnected CI only')
    with appliance(vm, False) as (g, _):
        tests = inventory(vm, g)
        save(vm, 'stage-isolated-qa')
        for path in (str(guest.ROOT), str(guest.OUT), ENTRY, UNIT, LINK):
            require(not g.exists(path) and not g.is_symlink(path)
                    and g.realpath(str(Path(path).parent)) == str(Path(path).parent), 'unexpected QA destination')
        g.mkdir_mode(str(guest.ROOT), 0o755)
        g.mkdir_mode(str(guest.ROOT / 'test'), 0o755)
        for name in guest.SOURCES:
            path = HERE / (name + '.py')
            require(path.resolve(strict=True) == path and path.is_file(), 'invalid helper')
            g.write(str(guest.ROOT / path.name), path.read_bytes())
            g.chmod(0o444, str(guest.ROOT / path.name))
        for name, data in tests.items():
            path = str(guest.ROOT / 'test' / name)
            g.write(path, data)
            g.chmod(0o444, path)
        g.ln_s(str(native.APP / 'main.cjs'), str(guest.ROOT / 'main.cjs'))
        g.write(ENTRY, ('[Desktop Entry]\nType=Application\nOnlyShowIn=Ming;\nName=Offline listening acceptance\n'
                        f'Exec=/usr/bin/python3 -IB {guest.ROOT}/listening_guest.py\n').encode())
        g.write(UNIT, f"""[Unit]
Description=Offline listening completion marker
ConditionVirtualization=vm
After=local-fs.target
[Service]
Type=simple
User=mingtester
NoNewPrivileges=yes
ExecStart=/bin/sh -c 'until test -f {guest.OUT}/done; do sleep 1; done; echo MING_LISTENING_DONE!'
RuntimeMaxSec=780
StandardInput=null
StandardOutput=file:/dev/ttyS0
StandardError=null
""".encode())
        for path in (ENTRY, UNIT):
            g.chmod(0o644, path)
        g.ln_s('../' + Path(UNIT).name, LINK)


def number(value, low=0, high=2**32):
    return type(value) is int and low <= value <= high


def desktop(data):
    require(type(data) is dict and set(data) <= set(FLAGS + CYCLES + ('failures', 'stage'))
            and data['stage'] in guest.STAGES and type(data['failures']) is dict
            and all(k in guest.STAGES and v in guest.ERRORS for k, v in data['failures'].items())
            and all(type(data.get(k, False)) is bool for k in FLAGS), 'unexpected guest fields')
    full = True
    for key in CYCLES:
        row = data.get(key, {})
        flags = {'zero_exit', 'drained', 'restricted', 'partial_pss', 'gio_pid_verified',
                 'runtime_inode','window_verified','argv_exact','argv_flattened'}
        fields = {'window_ms', 'pss_kib', 'pss_processes', 'processes', 'renderers', 'cpu_tenths_pct'}
        if key == 'play':
            fields.update(('signal_samples', 'left_peak', 'right_peak'))
        if type(row) is dict and 'diagnostics' in row:
            measurements = row['diagnostics']
            require(data['failures'].get(key) == 'TimeoutError' and type(measurements) is dict and
                    set(measurements) <= set(guest.TRACE) and all(type(v) is bool for v in measurements.values()),
                    'unexpected launch fields')
            row = {k:v for k,v in row.items() if k != 'diagnostics'}
        require(type(row) is dict and set(row) <= fields | flags
                and all(number(row[k]) for k in fields & row.keys())
                and all(type(row[k]) is bool for k in flags & row.keys()), 'unexpected launch fields')
        full = full and (set(row) == fields | flags and row['zero_exit'] and row['drained'] and row['restricted']
                and row['gio_pid_verified'] and row['runtime_inode'] and row['window_verified']
                and 0 < row['window_ms'] <= 60000 and row['pss_kib'] > 0
                and 0 < row['renderers'] < row['processes'] <= 128
                and 0 < row['pss_processes'] <= row['processes']
                and row['partial_pss'] == (row['pss_processes'] != row['processes'])
                and (key != 'play' or row['signal_samples'] == 3 and min(row['left_peak'], row['right_peak']) > 30))
    return bool(full and data['stage'] == 'complete' and not data['failures'] and all(data.get(k) for k in FLAGS))


def ui(label, raw, exited):
    # Return only known names and bounded readings. Never export errors, URLs,
    # tokens, report text or attempt to infer a pass from a partial set.
    expected = native.CHECKS if label == 'local' else guest.PROVIDERS
    checks = raw.get('checks')
    require(type(checks) is list and tuple(checks) == expected[:len(checks)], 'unexpected UI sequence')
    passed = (exited is True and raw.get('ok') is True and raw.get('synthetic') is True and raw.get('muted') is True
              and raw.get('electron') == '45.4.1' and tuple(checks) == expected and 'error' not in raw)
    row = dict(checks=checks, passed=False, next_step=(expected[len(checks)] if len(checks) < len(expected) else None))
    if label == 'local':
        audio = raw.get('audio') or {}
        elapsed = audio.get('elapsed')
        passed = (passed and number(raw.get('readyMs'), 1, 45000) and audio.get('duration') == 16
                  and number(audio.get('decoded'), 1) and type(elapsed) in (float, int) and .3 < elapsed <= 16
                  and raw.get('saved') == dict(queue=5, history=2, theme='dark', scale=200))
        if passed:
            row.update(decoded_bytes=audio['decoded'], elapsed_ms=round(elapsed*1000), ready_ms=raw['readyMs'],
                       profile_saved=True, duration_s=16)
    else:
        passed = (passed and raw.get('nativeDialogs') == 'simulated' and raw.get('logout') == 3
                  and number(raw.get('decodedBytes'), 1))
        if passed:
            row.update(decoded_bytes=raw['decodedBytes'], logout=3, native_dialogs='simulated')
    row['passed'] = passed
    return row


def frame(raw):
    with Image.open(io.BytesIO(raw)) as im:
        require(im.format == 'PNG' and 300 <= im.width < 1280 and 300 <= im.height < 800
                and not im.is_animated and painted(im), 'invalid synthetic application frame')
        out = io.BytesIO()
        picture = im.convert('RGB')
        picture.info.clear()
        picture.save(out, format='PNG')
        return out.getvalue()


def inspect(vm, g):
    inventory(vm, g)
    vm.report.update(product_verified=True, oobe_preserved=True)
    data = json.loads(read(g, str(guest.OUT / 'report'), 8192))
    passed = desktop(data)
    vm.report.update(results=data, frames={})
    for label, names in FRAMES.items():
        save(vm, 'inspect-' + label)
        folder = guest.OUT / label
        path = str(folder / 'report.json')
        if not g.exists(path):
            vm.report[label] = dict(passed=False, missing=True)
            passed = False
            continue
        row = ui(label, json.loads(read(g, path, 16384)), data.get(label))
        vm.report[label] = row
        passed = passed and row['passed']
        save(vm, 'frames-' + label)
        if row['passed']:
            for name in names:
                image = frame(read(g, str(folder / (name + '.png')), 4 * 1024**2))
                filename = 'verified-' + name + '.png'
                (vm.evidence / filename).write_bytes(image)
                vm.report['frames'][filename] = sha(image)
    vm.report['passed'] = bool(passed and vm.report['completed'] and len(vm.report['frames']) == 8)


def exercise_listening(vm, secret):
    bound(vm, 'installed')
    save(vm, 'installed')
    run.normal_power(vm, 'shutdown')
    save(vm, 'inspect-package')
    prepare(vm)
    save(vm, 'offline-relogin')
    vm.boot('ab')
    bound(vm, 'ab')
    login(vm, secret)
    save(vm, 'measurement')
    deadline = monotonic() + 630
    with (vm.work / 'ab.serial').open('rb') as serial:
        tail = b''
        while monotonic() < deadline:
            vm.alive()
            tail = tail[-24:] + serial.read(65536)
            if b'MING_LISTENING_DONE!' in tail:
                vm.report['completed'] = True
                break
            sleep(.5)
    bound(vm, 'ab')
    save(vm, 'poweroff')
    run.normal_power(vm, 'shutdown')
    vm.report['clean_shutdown'] = True
    save(vm, 'readback')
    with appliance(vm, True) as (g, _):
        inspect(vm, g)
    save(vm, 'finished' if vm.report['passed'] else 'incomplete')


def main(folder, memory):
    require(ci_only() and memory in (2048, 4096) and PIN.resolve(strict=True) == PIN and PIN.is_file(),
            'expected disconnected CI request')
    commit, number_id = os.environ['GITHUB_SHA'], os.environ['GITHUB_RUN_ID']
    require(re.fullmatch('[a-f0-9]{40}', commit) and re.fullmatch('[1-9][0-9]{5,15}', number_id), 'missing QA identity')
    media = folder / 'listening-media'
    require(media.resolve(strict=True) == media and not (media / 'build.json').is_symlink(), 'unexpected media')
    report = pin(PIN.read_text(), json.loads((media / 'build.json').read_bytes()))
    os.environ['CANDIDATE_SHA'] = report['source_commit']
    iso = run.verified_iso(media)
    with tempfile.TemporaryDirectory(prefix='ming27-', dir='/tmp') as tmp:
        work = Path(tmp)
        private = work / 'private'
        private.mkdir(mode=0o700)
        shutil.copyfile(media / 'build.json', private / 'build.json')
        vm = run.VM(work, private, 'bios', memory)
        vm.ab_check = 'listening'
        vm.metrics = vm.extended = vm.interaction_check = vm.observe_display = False
        vm.performance_check = None
        vm.evidence = folder / 'listening-results'
        vm.evidence.mkdir()
        vm.report = dict(report, schema=1, side='installed-listening', network='none', firmware='bios',
                         memory_mib=memory, architecture='amd64', kvm=True, qa_commit=commit, qa_run=number_id,
                         passed=False, completed=False, product_overlay=False, production_requests=False,
                         ui='shipped Electron 45.4.1, muted synthetic PCM, simulated provider dialogs',
                         provider='loopback HTTPS fixture, synthetic Jellyfin users, process-local CA',
                         desktop_entry='Gio.DesktopAppInfo.launch ming-music.desktop with app launch context, repeat in same profile',
                         playback='stereo 800/1200 Hz calibration, software null sink monitor only',
                         metrics='window map latency, 1s process CPU and accessible session PSS, not peak RSS')
        try:
            save(vm, 'clean-install')
            run.exercise(vm, iso, 1)
            require(vm.report['passed'], 'incomplete')
        except Exception as error:
            name = type(error).__name__
            if str(error) in SAFE_REASONS:
                vm.report['failure_reason'] = str(error)
            vm.report.update(passed=False, failure_class=name if name in guest.ERRORS else 'other')
            save(vm, vm.report['stage'])
            raise
        finally:
            vm.stop()


if __name__ == '__main__':
    try:
        require(len(sys.argv) == 3, 'expected folder and memory')
        main(Path(sys.argv[1]).resolve(strict=True), int(sys.argv[2]))
    except Exception:
        raise SystemExit(1) from None
