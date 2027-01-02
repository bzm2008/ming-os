"""Run two fresh installations serially per KVM runner, never touching the source images."""
import hashlib
import io
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
from time import monotonic, sleep

from PIL import Image

import ab_compare
import ab_guest as guest
import run
from owner_probe import login, private_network
from performance_beta2 import disk_sample
from update_fixture import appliance, identity, require
from workspace_probe import read, verify_oobe

HERE = Path(__file__).resolve().parent
BASE = ('52245909844', '840c035ac465630abb3e45ed395cd2292239c8bb',
        '83c3a882c04bce82d7240f577bceb927eeb97e04679dba4ba6710244879ad3ad', 1859053568)
ENTRY = '/etc/xdg/autostart/ming-qa-ab.desktop'
UNIT = '/etc/systemd/system/ming-qa-ab.service'
LINK = '/etc/systemd/system/multi-user.target.wants/ming-qa-ab.service'
NUMBERS = {'terminal_input_upper_ms', 'search_patch', 'action_at_ms', 'gpu_busy_pct', 'search_m', 'scroll_px', 'mapped_ms', 'paint_ms', 'response_ms', 'response_low_ms', 'control_pixels',
           'resident_before', 'reused', 'processes', 'pss_kib', 'pss_missing', 'cpu_ms',
           'read_bytes', 'write_bytes', 'io_missing', 'screenshot'}
ERRORS = ('RuntimeError', 'TimeoutExpired', 'FileNotFoundError', 'PermissionError',
          'CalledProcessError', 'AssertionError', 'KeyError', 'OSError', 'ValueError',
          'AttributeError', 'ImportError', 'ModuleNotFoundError', 'TypeError', 'Error',
          'BadMatch', 'BadDrawable', 'BadWindow', 'NoSuchProcess', 'AccessDenied')


def request(text):
    lines = text.splitlines()
    require(len(lines) in (1, 2) and re.fullmatch(r'(pilot|full|hour) [0-9]{2}', lines[0]), 'bad mode')
    pins = {'baseline': BASE}
    if len(lines) == 2:
        require(re.fullmatch(r'[1-9][0-9]{5,15} [0-9a-f]{40} [0-9a-f]{64} [1-9][0-9]{8,9}', lines[1]),
                'bad candidate')
        number, commit, digest, size = lines[1].split()
        require(commit != BASE[1] and digest != BASE[2], 'expected distinct candidate')
        pins['candidate'] = (number, commit, digest, int(size))
    return lines[0].split()[0], pins


def ci_only():
    return (__debug__ and sys.platform == 'linux' and os.geteuid() == 0
            and os.environ.get('CI') == os.environ.get('GITHUB_ACTIONS') == 'true'
            and os.environ.get('GITHUB_REPOSITORY') == 'bzm2008/ming-os'
            and os.environ.get('GITHUB_REF') == 'refs/heads/codex/ming-os-27-release'
            and Path('/dev/kvm').is_char_device() and private_network())


def bound(vm, phase):
    build = identity(vm)
    require(ci_only() and phase in ('installed', 'ab')
            and vm.ab_check in ('pilot', 'full', 'hour', 'session-ui', 'skylight', 'listening')
            and vm.memory == vm.report['memory_mib'] in (2048, 4096) and vm.size == (1280, 800)
            and vm.firmware == 'bios' and not any((vm.flags, vm.metrics, vm.extended, vm.observe_display))
            and not any(v for k, v in vars(vm).items() if k.endswith('_check') and k != 'ab_check')
            and build['build_id'] == vm.report['build_id'] and build['iso_sha256'] == vm.report['iso_sha256'],
            'incorrect guest')
    args = ['qemu-system-x86_64', '-machine', 'q35,accel=kvm', '-cpu', 'host', '-m', str(vm.memory),
            '-smp', '4', '-vga', 'std', '-display', 'none', '-nic', 'none', '-no-reboot',
            '-device', 'qemu-xhci', '-device', 'usb-tablet', '-qmp', f'unix:{vm.work}/qmp,server=on,wait=off',
            '-drive', f'file={vm.disk},if=virtio,format=qcow2', '-serial', f'file:{vm.work}/{phase}.serial']
    if phase == 'ab':
        args.extend(['-smbios', 'type=1,manufacturer=QEMU,product=MingQAApps'])
    record = json.loads((vm.out / f'{phase}-media.json').read_bytes())
    require(vm.proc.args == args + ['-boot', 'order=c'] and record == dict(
                phase=phase, firmware='bios', memory_mib=vm.memory, network='none',
                drives=[dict(name='disposable.qcow2', type='qcow2', readonly=False)])
            and json.loads((vm.out / 'live-media.json').read_bytes())['network'] == 'none'
            and json.loads((vm.out / 'wizard.json').read_bytes())['blank_disk_only'] is True
            and vm.call('query-kvm')['enabled'] is True, 'unexpected hardware or media')
    vm.alive()


def prepare(vm):
    require(ci_only(), 'CI only')
    with appliance(vm, False) as (g, build):
        verify_oobe(g)
        for path in (str(guest.ROOT), ENTRY, UNIT, LINK, str(guest.OUT)):
            require(not g.exists(path) and not g.is_symlink(path)
                    and g.realpath(str(Path(path).parent)) == str(Path(path).parent), 'unexpected fixture')
        g.mkdir_mode(str(guest.ROOT), 0o755)
        for name in guest.SOURCES:
            script = name + '.py'
            path = str(guest.ROOT / script)
            g.write(path, (HERE / script).read_bytes())
            g.chmod(0o644, path)
        command = f'/usr/bin/python3 -IB {guest.ROOT}/ab_guest.py {build["source_commit"]} {vm.ab_check}'
        g.write(ENTRY, ('[Desktop Entry]\nType=Application\nOnlyShowIn=Ming;\n'
                        'Name=Offline application measurements\nExec=' + command + '\n').encode())
        # No guest log or process output goes to the host. Only a fixed marker
        # signals that the desktop script finished writing its private files.
        g.write(UNIT, f'''[Unit]
Description=Disposable application probe completion marker
ConditionVirtualization=vm
After=local-fs.target
[Service]
Type=simple
User=mingtester
ExecStart=/bin/sh -c 'until test -f {guest.OUT}/done; do sleep 1; done; echo MING_AB_DONE'
RuntimeMaxSec={5100 if vm.ab_check == 'hour' else 1300}
NoNewPrivileges=yes
StandardInput=null
StandardOutput=file:/dev/ttyS0
StandardError=null
'''.encode())
        for path in (ENTRY, UNIT):
            g.chmod(0o644, path)
        g.ln_s('../' + Path(UNIT).name, LINK)


def number(n):
    return type(n) is int and 0 <= n < 2**52


def validated(data, mode):
    allowed = guest.PRIMARY + (() if mode == 'pilot' else guest.OTHER)
    require(set(data) <= {'initial', 'final', 'elapsed_ms', 'start_services', 'end_services', 'apps',
                          'idle_ms', 'idle', 'idle_services', 'xdg', 'endurance', 'quiet'}
            and tuple(data['apps']) == allowed[:len(data['apps'])], 'invalid report')
    if 'xdg' in data:
        xdg = data['xdg']
        require(set(xdg) == {'declared', 'eligible', 'missing_or_invalid', 'reviewed'}
                and all(number(xdg[k]) for k in xdg if k != 'reviewed')
                and xdg['eligible'] + xdg['missing_or_invalid'] <= xdg['declared']
                and all(k in guest.AUTOSTART and number(v) and v <= 1 for k, v in xdg['reviewed'].items()),
                'invalid autostart inventory')
    for key in ('initial', 'idle', 'final'):
        if key in data:
            row = data[key]
            require(type(row) is list and len(row) == len(ab_compare.COUNTERS) and all(map(number, row)), 'invalid counters')
    for key in ('start_services', 'idle_services', 'end_services'):
        for name, pair in data.get(key, {}).items():
            require(name in guest.SERVICES and type(pair) is list and len(pair) == 3
                    and all(map(number, pair)), 'invalid service')
    require(number(data.get('elapsed_ms', 0)) and number(data.get('idle_ms', 0)), 'invalid duration')
    if 'quiet' in data or 'endurance' in data:
        require(mode == 'hour' and type(data['endurance']) is list and type(data['quiet']) is list
                and len(data['quiet']) <= len(data['endurance']) <= 100, 'invalid endurance')
        for row in data['quiet']:
            require(type(row) is list and len(row) == len(ab_compare.COUNTERS) + 1 and all(map(number, row)), 'invalid quiet interval')
        for row in data['endurance']:
            validate_row(row)
    for name, samples in data['apps'].items():
        require(type(samples) is list and 1 <= len(samples) <= guest.attempts(name, mode),
                'invalid sample count')
        for row in samples:
            validate_row(row)
    return data


def validate_row(row):
    require(row.get('stage') in guest.STAGES and set(row) <= NUMBERS | {'stage', 'error'}
            and all(number(row[k]) for k in NUMBERS & set(row)), 'invalid sample')
    if 'error' in row and row['error'] not in ERRORS:
        row['error'] = 'other'
    if row['stage'] == 'closed':
        require('error' not in row and 0 <= row['mapped_ms'] <= row['paint_ms'] <= 35000
                and row['processes'] > 0 and row['reused'] in (0, 1), 'invalid success')
    if 'response_ms' in row or 'response_low_ms' in row:
        require(0 <= row['response_low_ms'] <= row['response_ms'] <= 4000, 'invalid timing interval')
    require(row.get('search_m', 0) <= 1 and row.get('gpu_busy_pct', 0) <= 100
            and row.get('scroll_px', 0) <= 150 and row.get('screenshot', 0) <= 1, 'invalid evidence')


def save(vm, stage):
    vm.report['stage'] = stage
    target = vm.evidence / 'report.json'
    tmp = target.with_suffix('.tmp')
    tmp.write_text(json.dumps(vm.report, indent=2) + '\n')
    tmp.replace(target)
    print(vm.report['side'], stage, flush=True)


def confirm_search(g, rows):
    """Read only a tightly bounded synthetic field. Never export OCR text or a failed crop."""
    for i, row in enumerate(rows):
        if row.get('search_patch') != 1:
            continue
        raw = read(g, str(guest.OUT / f'input-{i}.png'), 131072)
        with Image.open(io.BytesIO(raw)) as image:
            require(image.format == 'PNG' and image.size == (264, 40), 'unexpected search crop')
            for scale in (3, 5):
                clean = io.BytesIO()
                image.convert('L').resize((264*scale, 40*scale)).save(clean, format='PNG')
                text = subprocess.check_output(['tesseract', 'stdin', 'stdout', '-l', 'eng', '--psm', '7'],
                                               input=clean.getvalue(), timeout=8, stderr=subprocess.DEVNULL)
                if re.sub(rb'[^a-z]', b'', text.lower()) == b'mingcalculator':
                    row['search_ocr'] = 1
                    break


def inspect(vm):
    with appliance(vm, True) as (g, build):
        verify_oobe(g)
        data = validated(json.loads(read(g, str(guest.OUT / 'report'), 262144)), vm.ab_check)
        if 'initial' in data:
            total = data['initial'][0]
            require(vm.memory * 800 <= total <= vm.memory * 1024 and all(
                data[key][0] == total and 0 < data[key][1] <= total
                for key in ('initial', 'idle', 'final') if key in data), 'unexpected memory profile')
        vm.report['results'] = data
        missing = vm.report['unverified_launch'] = []
        responses = vm.report['response_unresolved'] = []
        for name in guest.PRIMARY + (() if vm.ab_check == 'pilot' else guest.OTHER):
            rows = data['apps'].get(name, [])
            if name == 'search':
                confirm_search(g, rows)
            if len(rows) != guest.attempts(name, vm.ab_check) or not all(r['stage'] == 'closed' for r in rows):
                missing.append(name)
            if name in guest.PRIMARY and (len(rows) != guest.attempts(name, vm.ab_check)
                                          or any('response_ms' not in r for r in rows)
                                          or name == 'store' and not all(r.get('scroll_px') for r in rows)
                                          or name == 'search' and not all(r.get('search_m') or r.get('search_ocr') for r in rows)):
                responses.append(name)
            if rows and rows[0].get('screenshot') == 1:
                raw = read(g, str(guest.OUT / (name + '.png')), 8*1024**2)
                with Image.open(io.BytesIO(raw)) as im:
                    require(im.format == 'PNG' and 220 <= im.width <= 2000 and 110 <= im.height <= 1400
                            and (name == 'terminal' or guest.painted(im)), 'invalid application window')
                    if name == 'terminal':
                        typed = read(g, str(guest.OUT / 'terminal-input.png'), 2*1024**2)
                        with Image.open(io.BytesIO(typed)) as loaded:
                            cleared = guest.terminal_region(im)
                            require(loaded.format == 'PNG' and loaded.size == cleared.size
                                    and guest.change(cleared, loaded.convert('RGB')) > 180
                                    and rows[0]['terminal_input_upper_ms'] == rows[0]['paint_ms'],
                                    'missing typed/cleared terminal evidence')
                            loaded.convert('RGB').save(vm.evidence / 'terminal-input.png')
                    path = vm.evidence / (name + '.png')
                    im.convert('RGB').save(path)
                    rows[0]['png_sha256'] = hashlib.sha256(path.read_bytes()).hexdigest()
            elif name not in missing:
                missing.append(name)
        vm.report['response_coverage'] = not responses
        if 'idle' in data:
            vm.report['idle'] = ab_compare.idle(data)
        if vm.ab_check == 'hour':
            vm.report['rotation'] = guest.ROTATION
            vm.report['endurance_passed'] = False
            if len(data.get('quiet', [])) == 100 and all(
                    row['stage'] == 'closed' for row in data['endurance']):
                summary = vm.report['endurance'] = ab_compare.endurance(data['quiet'])
                vm.report['endurance_passed'] = not summary['growth_alerts']
        vm.report['launch_passed'] = bool(not missing and data.get('elapsed_ms') and 'final' in data
                                          and vm.report.get('completed') and vm.report.get('clean_shutdown'))


def exercise_apps(vm, secret):
    if vm.ab_check == 'session-ui':
        from session_probe import exercise_session
        return exercise_session(vm, secret)
    if vm.ab_check == 'listening':
        from listening_probe import exercise_listening
        return exercise_listening(vm, secret)
    if vm.ab_check == 'skylight':
        from skylight_probe import exercise_skylight
        return exercise_skylight(vm, secret)
    bound(vm, 'installed')
    save(vm, 'installed')
    run.normal_power(vm, 'shutdown')
    prepare(vm)
    save(vm, 'offline_relogin')
    start = monotonic()
    vm.boot('ab')
    bound(vm, 'ab')
    login(vm, secret)
    vm.report['boot_to_login_submit_ms'] = guest.ms(start)
    save(vm, 'sample')
    before = disk_sample(vm)
    deadline = monotonic() + {'pilot': 450, 'full': 1100, 'hour': 4800}[vm.ab_check]
    with (vm.work / 'ab.serial').open('rb') as serial:
        pending = b''
        while monotonic() < deadline:
            vm.alive()
            pending = pending[-20:] + serial.read(65536)
            if b'MING_AB_DONE' in pending:
                vm.report['completed'] = True
                break
            sleep(.5)
    bound(vm, 'ab')
    vm.report['disk'] = {k: v - before[k] for k, v in disk_sample(vm).items()}
    save(vm, 'poweroff')
    run.normal_power(vm, 'shutdown')
    vm.report['clean_shutdown'] = True
    save(vm, 'inspect')
    inspect(vm)
    save(vm, 'finished')


def main(folder, memory):
    require(ci_only() and memory in (2048, 4096), 'expected private KVM runner')
    mode, pins = request((HERE / 'ab-request').read_text())
    qa_commit = os.environ['GITHUB_SHA']
    qa_run = os.environ['GITHUB_RUN_ID']
    require(re.fullmatch('[a-f0-9]{40}', qa_commit) and re.fullmatch('[1-9][0-9]{5,15}', qa_run),
            'missing workflow identity')
    pair = secrets.token_hex(8)  # Non-secret label for this single process / sequential runner only.
    reports = {}
    for side, (number, commit, digest, size) in pins.items():
        media = folder / ('ab-' + side)
        require(media.resolve() == media and (media / 'build.json').is_file()
                and not (media / 'build.json').is_symlink(), 'untrusted media path')
        build = json.loads((media / 'build.json').read_bytes())
        version = '27.0.0-rc.3' if side == 'baseline' else '27.0.0'
        require((commit, digest, size, version) == (build['source_commit'], build['iso_sha256'],
                build['iso_size'], build['version']), 'media pin mismatch')
        os.environ['CANDIDATE_SHA'] = commit
        iso = run.verified_iso(media)
        with tempfile.TemporaryDirectory(prefix='ming27-', dir='/tmp') as temp:
            work = Path(temp)
            private = work / 'private'
            private.mkdir(mode=0o700)
            shutil.copyfile(media / 'build.json', private / 'build.json')
            vm = run.VM(work, private, 'bios', memory)
            vm.ab_check = mode
            vm.metrics = vm.extended = vm.interaction_check = vm.observe_display = False
            vm.performance_check = None
            vm.evidence = folder / 'ab-results' / side
            vm.evidence.mkdir(parents=True)
            vm.report = dict(schema=3, pair=pair, side=side, mode=mode, iso_run=number, memory_mib=memory,
                             qa_commit=qa_commit, qa_run=qa_run, iso_size=size, version=version,
                             build_id=build['build_id'], iso_sha256=digest, source_commit=commit,
                             launch_passed=False, graphics='std VGA', network='none', vcpus=4, firmware='bios',
                             gpu='optional guest gpu_busy_percent, absent means unavailable',
                             counter_keys=ab_compare.COUNTERS, service_fields=['cpu_ms', 'pss_kib', 'processes'],
                             interactions='search: m; store: wheel down; browser: Ctrl+L; other primary: Tab',
                             order='first invocation since login, then reopen after close; shared caches retained')
            try:
                save(vm, 'install')
                run.exercise(vm, iso, 1)
                reports[side] = vm.report
            except Exception as exc:
                vm.report['failure_class'] = type(exc).__name__ if type(exc).__name__ in ERRORS else 'other'
                save(vm, vm.report['stage'])
                raise
            finally:
                vm.stop()
    if len(reports) == 2:
        paired = ab_compare.compare(reports['baseline'], reports['candidate'])
        (folder / 'ab-results' / 'paired.json').write_text(json.dumps(paired, indent=2) + '\n')


if __name__ == '__main__':
    try:
        require(len(sys.argv) == 3, 'expected folder and memory')
        main(Path(sys.argv[1]).resolve(), int(sys.argv[2]))
    except Exception as error:
        print('Benchmark stopped:', type(error).__name__, flush=True)
        raise SystemExit(1) from None
