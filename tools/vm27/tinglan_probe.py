"""Pinned RC3 offline KVM comparison. Export fixed measurements and synthetic app frames only."""
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import sys
import tarfile
import tempfile
import time

import coco_guest
import coco_probe
import tinglan_guest as guest
from update_fixture import appliance, identity, require

HERE = Path(__file__).resolve().parent
PIN = HERE / 'tinglan-candidate'
MODE = HERE / 'tinglan-mode'
BRANCH = 'refs/heads/codex/ming-os-27-rc3'
SMBIOS = 'type=1,manufacturer=QEMU,product=MingQATinglan'
ENTRY = '/etc/xdg/autostart/ming-qa-tinglan.desktop'
SOURCE = '/usr/share/doc/ming-music/source.tar.xz'
PROBE_HASHES = {
    'probe.cjs': '2b32fc2171e20dea11363d84b2e08a865b7b539dcb003eca01d9959feb7d2f09',
    'signal.cjs': '7d81b403c3796557929eed41271ef25b8b119fe9789e8425f4446eab9a421d79',
}
PICTURES = ('library', 'dark', 'large-text', 'narrow')
EVENTS = ('done',)
TOP_FLAGS = ('offline', 'native_installed', 'original_absent_before', 'original_profile_unchanged_by_tinglan',
             'tinglan_remove_prompt', 'coco_remove_prompt', 'tinglan_removed', 'tinglan_data_retained',
             'coco_removed', 'coco_data_retained', 'dpkg_clean')
STAGES = ('session', 'installed_identity', 'coco_install', 'coco_playback', 'tinglan_playback', 'tinglan_ui',
          'coexistence', 'tinglan_removal', 'coco_removal', 'dpkg_readback', 'done', 'failed')
NATIVE_FLAGS = ('pending_client_list', 'desktop', 'renderer_restricted', 'partial_pss', 'audio_hda', 'tone_verified', 'reopened_existing_profile')
NATIVE_NUMBERS = ('failure_line', 'failure_call', 'opens', 'exits', 'first_window_ms', 'max_window_ms', 'max_renderers', 'max_processes',
                  'first_pss_kib', 'max_pss_kib', 'last_pss_kib', 'pss_processes', 'cpu_peak_pct', 'observations',
                  'left_peak', 'right_peak', 'elapsed_s', 'signal_samples', 'audio_first_signal_ms')
UI_FLAGS = ('electron_45_4_1', 'profile_saved', 'passed')
UI_NUMBERS = ('ready_ms', 'decoded_bytes', 'duration_s', 'elapsed_s')


def ci_only():
    return (os.environ.get('GITHUB_ACTIONS') == os.environ.get('CI') == 'true'
            and os.environ.get('GITHUB_REPOSITORY') == 'bzm2008/ming-os'
            and os.environ.get('GITHUB_REF') == BRANCH and Path('/dev/kvm').is_char_device())


def candidate(media, memory, mode, scenario):
    pin = PIN.read_text()
    require(re.fullmatch(r'[1-9][0-9]{5,15} [a-f0-9]{40} [a-f0-9]{64} [1-9][0-9]{8,9}\n?', pin),
            'invalid four-field candidate pin')
    run_id, sha, digest, size = pin.split()
    build = json.loads((media / 'build.json').read_bytes())
    require(memory in (2048, 4096) and mode == MODE.read_text().strip() in ('short', 'hour')
            and scenario in guest.SCENARIOS and (scenario == 'pair') == (mode == 'short')
            and run_id.isdecimal() and re.fullmatch('[a-f0-9]{64}', digest)
            and re.fullmatch('[a-f0-9]{40}', sha) and sha == os.environ['CANDIDATE_SHA']
            and build['source_commit'] == sha and build['iso_sha256'] == digest
            and type(build['iso_size']) is int and build['iso_size'] == int(size) and build['architecture'] == 'amd64'
            and build['version'] == '27.0.0-rc.3' and build['release_eligible'] is True and build['profile'] == 'beta-candidate'
            and re.fullmatch('2700-rc3-'+sha[:12]+r'-[0-9]{8}T[0-9]{6}Z',build['build_id']),
            'candidate identity mismatch')
    return dict(schema=1, run_id=run_id, source_commit=sha, iso_sha256=digest, iso_size=int(size),
                memory_mib=memory, mode=mode, scenario=scenario, version=build['version'], firmware='bios',
                network='none', test_seconds_per_player=coco_guest.MODES[mode][1],
                cycles_per_player=coco_guest.MODES[mode][0], coco_deb_sha256=coco_guest.DIGEST,
                production_component_overlay=False, passed=False)


def stage(vm, name):
    vm.report['stage'] = name
    coco_probe.write_report(vm.report_path, vm.report)
    print('Tinglan offline:', name, flush=True)


def records(g, name):
    return [line.splitlines() for line in g.read_file('/var/lib/dpkg/status').split(b'\n\n') if line.startswith(
        ('Package: ' + name + '\n').encode())]


def installed(g, name, version, architecture):
    rows = records(g, name)
    return len(rows) == 1 and {b'Status: install ok installed', ('Version: '+version).encode(),
                               ('Architecture: '+architecture).encode()} <= set(rows[0])


def packaged_tests(vm, g):
    require(g.realpath(SOURCE) == SOURCE and g.is_file(SOURCE) and 0 < g.filesize(SOURCE) < 64 * 1024**2,
            'missing corresponding source')
    archive = vm.work / 'ming-music-source.tar.xz'
    g.download(SOURCE, str(archive))
    with tarfile.open(archive, 'r:xz') as source:
        for filename, digest in PROBE_HASHES.items():
            member = source.getmember('source/ming/test/' + filename)
            require(member.isfile() and 0 < member.size < 65536, 'unexpected QA source member')
            data = source.extractfile(member).read()
            require(hashlib.sha256(data).hexdigest() == digest, 'pinned QA source mismatch')
            g.write(str(guest.ROOT / 'test' / filename), data)
        main = source.getmember('source/ming/main.cjs')
        require(main.isfile() and 0 < main.size < 65536 and source.extractfile(main).read() ==
                g.read_file(str(guest.APP / 'main.cjs')), 'packaged runtime differs from corresponding source')
    archive.unlink()
    # Probe entrypoint uses require('../main.cjs'). Symlink in the QA directory,
    # so Node loads the unchanged installed application's normal sibling modules.
    g.ln_s(str(guest.APP / 'main.cjs'), str(guest.ROOT / 'main.cjs'))


def prepare(vm):
    with appliance(vm, False) as (g, build):
        require(installed(g, 'ming-music', guest.VERSION, 'all') and not records(g, 'cocomusic')
                and g.is_file(str(guest.LAUNCHER)) and g.is_file(str(guest.DESKTOP))
                and g.is_file(str(guest.RUNTIME)) and not g.exists(str(guest.APP / 'test')),
                'unexpected initial music packages')
        for path in (str(guest.ROOT), str(guest.STATE), ENTRY):
            require(not g.exists(path) and not g.is_symlink(path), 'unexpected disposable fixture')
        g.mkdir(str(guest.ROOT))
        g.chmod(0o755, str(guest.ROOT))
        g.mkdir(str(guest.ROOT / 'test'))
        if vm.report['scenario'] in ('pair', 'coco'):
            target = str(guest.ROOT / 'cocomusic.deb')
            g.upload(str(vm.deb), target)
            g.chmod(0o644, target)
            require(g.filesize(target) == coco_guest.SIZE and g.checksum('sha256', target) == coco_guest.DIGEST,
                    'CoCo package readback mismatch')
        if vm.report['scenario'] in ('pair', 'tinglan'):
            packaged_tests(vm, g)
        for filename in ('tinglan_guest.py', 'coco_guest.py', 'owner_guest.py'):
            target = str(guest.ROOT / filename)
            g.write(target, (HERE / filename).read_bytes())
            g.chmod(0o644, target)
        command = ('/usr/bin/python3 -IB ' + str(guest.ROOT / 'tinglan_guest.py') + ' ' +
                   vm.report['mode'] + ' ' + vm.report['scenario'] + ' ' + build['source_commit'])
        g.write(ENTRY, ('[Desktop Entry]\nType=Application\nOnlyShowIn=Ming;\nName=Ming music test\nExec=' + command + '\n').encode())
        g.chmod(0o644, ENTRY)
        # Fixed enum relay with sender credentials, running under mingtester.
        service = '/etc/systemd/system/ming-qa-tinglan-relay.service'
        wanted = '/etc/systemd/system/multi-user.target.wants/ming-qa-tinglan-relay.service'
        require(not g.exists(service) and not g.is_symlink(service) and not g.exists(wanted)
                and not g.is_symlink(wanted), 'unexpected authorization relay')
        g.write(service, f'''[Unit]
ConditionVirtualization=vm
After=local-fs.target
Before=display-manager.service
[Service]
Type=simple
User=mingtester
RuntimeDirectory=ming-qa-tinglan
RuntimeDirectoryMode=0700
ExecStart={command} relay
RuntimeMaxSec=5400
NoNewPrivileges=yes
StandardInput=null
StandardOutput=file:/dev/ttyS0
StandardError=null
'''.encode())
        g.ln_s('../ming-qa-tinglan-relay.service', wanted)
        # One fixed end-of-test observation. No guest text or commands.
        for event in EVENTS:
            name = 'ming-qa-tinglan-' + event
            unit = '/etc/systemd/system/' + name
            link = '/etc/systemd/system/multi-user.target.wants/' + name + '.path'
            for path in (unit + '.path', unit + '.service', link):
                require(not g.exists(path) and not g.is_symlink(path), 'unexpected observer')
            g.write(unit + '.path', f'[Unit]\nConditionVirtualization=vm\n[Path]\nPathExists={guest.STATE / event}\n'.encode())
            g.write(unit + '.service', f"""[Unit]
ConditionVirtualization=vm
[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/bin/sh -ec 'test "$(cat /sys/class/dmi/id/product_name)" = MingQATinglan && echo MING_TINGLAN:{event} >/dev/ttyS0'
""".encode())
            g.ln_s('../' + name + '.path', link)


def auth(vm, secret, serial, label):
    require(re.fullmatch('[abcdefghjkmnpqrstuvwx23456789]{20}', secret), 'unexpected disposable credential shape')
    # The vendor fixture verified that one large QMP key batch can overrun
    # the virtual keyboard queue. Pace keys like login; stop if focus is lost.
    ready = f'MING_TINGLAN:authorize-{label};'.encode()
    abort = f'MING_TINGLAN:abort-{label};'.encode()
    for key in [*secret, 'ret']:
        events = serial.read_bytes()
        if ready not in events or abort in events:
            return False
        vm.key(key)
    return True


def wait_done(vm, secret):
    deadline = time.monotonic() + vm.report['test_seconds_per_player'] + 1650
    last = time.monotonic()
    observed = set()
    submitted = set()
    aborted = set()
    serial = vm.work / 'tinglan.serial'
    while time.monotonic() < deadline:
        vm.alive()
        events = serial.read_bytes()
        if b'MING_TINGLAN:relay-ready;' in events:
            vm.report['auth_relay_ready'] = True
        for name in ('tinglan', 'coco'):
            if f'MING_TINGLAN:authorize-{name};'.encode() in events and name not in observed:
                require(vm.report['scenario'] in ('pair', name) and vm.report.get('auth_relay_ready') is True,
                        'unexpected authorization request')
                observed.add(name)
                vm.report['observed_removal_auth'] = sorted(observed)
                if auth(vm, secret, serial, name):
                    submitted.add(name)
                    vm.report['submitted_removal_auth'] = sorted(submitted)
                    stage(vm, 'authorized_' + name + '_removal')
                else:
                    aborted.add(name)
                    vm.report['aborted_removal_auth'] = sorted(aborted)
                    stage(vm, 'aborted_' + name + '_removal_auth')
                last = time.monotonic()
            if f'MING_TINGLAN:abort-{name};'.encode() in events and name in observed:
                aborted.add(name)
                vm.report['aborted_removal_auth'] = sorted(aborted)
        if b'MING_TINGLAN:done' in events:
            return
        if time.monotonic() - last > 42:
            vm.key('shift')
            last = time.monotonic()
            print('Observing disconnected music guest', flush=True)
        time.sleep(.3 if time.monotonic() - last < 5 else 1)
    raise RuntimeError('guest observation timeout')


def number(value):
    return type(value) in (int, float) and math.isfinite(value) and 0 <= value < 10**9


def scalar_fields(data, flags, numbers, extras=()):
    require(type(data) is dict, 'invalid guest object')
    for key, value in data.items():
        require(key in extras or (key in flags and type(value) is bool) or (key in numbers and number(value)),
                'unexpected guest measurement')


def validate_removal(data):
    scalar_fields(data, ('request_verified', 'request_claimed', 'auth_requested'), ('focus_attempts',),
                  ('step', 'prompt', 'store_state', 'result', 'error', 'exit_code'))
    require(data.get('step') in guest.REMOVAL_STEPS and data.get('prompt') in guest.PROMPT_STATES
            and data.get('store_state') in guest.REMOVE_RESULTS and data.get('result') in ('passed', 'failed')
            and ('error' not in data or data['error'] in guest.REMOVE_ERRORS)
            and ('exit_code' not in data or type(data['exit_code']) is int and -256 <= data['exit_code'] <= 255),
            'unexpected removal diagnostic')
    if data['result'] == 'passed':
        require(data['step'] == 'complete' and data['store_state'] == 'succeeded' and data.get('exit_code') == 0
                and data.get('request_verified') is True and data.get('request_claimed') is True
                and 'error' not in data, 'unverified successful removal')


def removal_passed(data, label):
    removal = data.get(label + '_removal', {})
    return (removal.get('result') == 'passed' and data.get(label + '_removed') is True
            and data.get(label + '_data_retained') is True)


def verify_guest(data, mode, scenario):
    scalar_fields(data, TOP_FLAGS, (), ('stage', 'mode', 'scenario', 'coco', 'tinglan', 'ui', 'coexistence',
                                       'tinglan_removal', 'coco_removal', 'failures'))
    require(data.get('stage') in STAGES and data.get('mode') == mode and data.get('scenario') == scenario,
            'unexpected guest stage or identity')
    failures = data.get('failures', [])
    require(type(failures) is list and len(failures) <= len(STAGES) and all(value in STAGES for value in failures),
            'unexpected failure stage')
    require(not (data.get('stage') == 'done' and failures), 'completed guest has failed stages')
    for label in ('tinglan', 'coco'):
        key = label + '_removal'
        if key in data:
            validate_removal(data[key])
    if 'coco' in data:
        coco_probe.check_guest(data['coco'])
    if 'tinglan' in data:
        native = data['tinglan']
        scalar_fields(native, NATIVE_FLAGS, NATIVE_NUMBERS, ('status','startup_failure','failure_type'))
        require(native.get('startup_failure') in (None,'early_exit','window_timeout') and
                native.get('failure_type') in (None,'CalledProcessError','TimeoutExpired','FileNotFoundError',
                    'RuntimeError','ValueError','TimeoutError','PermissionError','OSError','AttributeError','KeyError','other'),
                'unrecognized startup diagnostic')
        if native.get('status')=='passed':
            require(not {'failure_line','failure_call','startup_failure','failure_type'}.intersection(native), 'failed startup')
        require(native.get('status') in ('launcher', 'cycles', 'audio', 'passed'), 'unexpected native phase')
    if 'ui' in data:
        ui = data['ui']
        scalar_fields(ui, UI_FLAGS, UI_NUMBERS, ('checks',))
        require(type(ui.get('checks', [])) is list and len(ui.get('checks', [])) <= len(guest.CHECKS)
                and all(item in guest.CHECKS for item in ui.get('checks', [])), 'unexpected UI observations')
    if 'coexistence' in data:
        scalar_fields(data['coexistence'], ('simultaneous_views', 'independent_close'), ())
    return data


def native_passed(data, mode):
    count, duration = coco_guest.MODES[mode]
    return (data.get('status') == 'passed' and data.get('opens') == data.get('exits') == count
            and all(data.get(key) is True for key in ('desktop', 'renderer_restricted', 'audio_hda',
                                                      'tone_verified', 'reopened_existing_profile'))
            and data.get('observations', 0) >= count and data.get('first_window_ms', 0) > 0
            and data.get('first_pss_kib', 0) > 0 and data.get('cpu_peak_pct', -1) >= 0
            and data.get('elapsed_s', 0) >= duration and data.get('signal_samples', 0) >= (300 if duration == 3600 else 3)
            and min(data.get('left_peak', 0), data.get('right_peak', 0)) > 30)


def ui_passed(data):
    return (all(data.get(key) is True for key in UI_FLAGS) and set(data.get('checks', [])) == set(guest.CHECKS)
            and data.get('duration_s') == 16 and data.get('elapsed_s', 0) > .3 and data.get('decoded_bytes', 0) > 0)


def images(vm, g, data):
    from PIL import Image

    found = []
    for filename in PICTURES:
        if filename not in data.get('ui', {}).get('checks', []):
            continue
        source = str(guest.UI / (filename + '.png'))
        require(g.realpath(source) == source and g.is_file(source) and 0 < g.filesize(source) < 4 * 1024**2,
                'unexpected synthetic image')
        target = vm.work / (filename + '.png')
        g.download(source, str(target))
        with Image.open(target) as picture:
            require(picture.format == 'PNG' and 300 <= picture.width <= 1300 and 300 <= picture.height <= 850,
                    'unexpected synthetic image dimensions')
            picture.convert('RGB').save(vm.report_path.parent / target.name, format='PNG')
        found.append(filename)
    vm.report['synthetic_ui_images'] = found


ROOT_STATES = ('resolving', 'awaiting_authorization', 'installing', 'readback', 'refreshing', 'succeeded')


def removal_journal(g, app, provider):
    path = '/var/log/ming-store-transactions.jsonl'
    if not g.is_file(path) or g.realpath(path) != path or g.statns(path)['st_uid'] != 0:
        return {'states': [], 'confirmed': False}
    if not 0 < g.filesize(path) < 1024**2:
        return {'states': [], 'confirmed': False}
    try:
        rows = [json.loads(line) for line in g.read_file(path).splitlines() if line]
    except (ValueError, TypeError):
        return {'states': ['other'], 'confirmed': False}
    if any(type(row) is not dict for row in rows):
        return {'states': ['other'], 'confirmed': False}
    selected = [row for row in rows if row.get('app_id') == app and row.get('provider') == provider
                and row.get('action') == 'remove']
    raw = [row.get('state') for row in selected]
    allowed = set(ROOT_STATES + guest.REMOVE_RESULTS)
    # Never export journal detail, request identifiers, usernames or paths.
    states = [state if state in allowed else 'other' for state in raw][:24]
    confirmed = (tuple(raw) == ROOT_STATES and len({row.get('request_id') for row in selected}) == 1
                 and all(row.get('request_id') for row in selected))
    return {'states': states, 'confirmed': confirmed}


def inspect(vm):
    with appliance(vm, True) as (g, _build):
        path = str(guest.RESULT)
        require(g.realpath(path) == path and g.is_file(path) and 2 < g.filesize(path) < 16384, 'missing guest report')
        data = verify_guest(json.loads(g.read_file(path)), vm.report['mode'], vm.report['scenario'])
        vm.report['guest'] = data
        scenario = vm.report['scenario']
        if scenario in ('tinglan', 'pair'):
            vm.report['tinglan_root_removal'] = removal_journal(g, 'ming-music', 'debian-apt')
        if scenario in ('coco', 'pair'):
            vm.report['coco_root_removal'] = removal_journal(g, 'cocomusic', 'vendor-official')
        vm.report['native_present_after'] = installed(g, 'ming-music', guest.VERSION, 'all')
        vm.report['coco_present_after'] = installed(g, 'cocomusic', '0.1.8', 'amd64')
        database = str(guest.PROFILE / 'config/os.ming.Music/music.db')
        vm.report['native_data_on_disk'] = (g.is_file(database) and g.realpath(database) == database
                                             and g.statns(database)['st_uid'] >= 1000
                                             and g.statns(database)['st_mode'] & 0o777 == 0o600
                                             and g.filesize(database) > 0)
        settings = [str(guest.PROFILE / 'config' / name / 'app-settings.json') for name in ('CoCo Music', 'cocomusic')]
        vm.report['coco_data_on_disk'] = any(g.is_file(path) and g.realpath(path) == path
                                               and g.statns(path)['st_uid'] >= 1000 and g.filesize(path) > 0
                                               for path in settings)
        if 'ui' in data:
            images(vm, g, data)
    mode, scenario = vm.report['mode'], vm.report['scenario']
    if scenario in ('pair', 'coco'):
        vm.report['coco_passed'] = (coco_probe.passed(data.get('coco', {}), mode)
                                    and removal_passed(data, 'coco') and vm.report['coco_root_removal']['confirmed']
                                    and not vm.report['coco_present_after'] and vm.report['coco_data_on_disk'])
    if scenario in ('pair', 'tinglan'):
        vm.report['tinglan_passed'] = (native_passed(data.get('tinglan', {}), mode) and ui_passed(data.get('ui', {}))
                                      and set(vm.report.get('synthetic_ui_images', [])) == set(PICTURES)
                                      and removal_passed(data, 'tinglan') and vm.report['tinglan_root_removal']['confirmed']
                                      and not vm.report['native_present_after'] and vm.report['native_data_on_disk'])
    if scenario == 'coco':
        vm.report['coco_passed'] = vm.report['coco_passed'] and vm.report['native_present_after']
    if scenario == 'tinglan':
        vm.report['tinglan_passed'] = vm.report['tinglan_passed'] and not vm.report['coco_present_after']
    if scenario == 'pair':
        vm.report['coexistence_passed'] = (data.get('original_profile_unchanged_by_tinglan') is True and
                                           data.get('coexistence') == {'simultaneous_views': True, 'independent_close': True})
    vm.report['passed'] = (data.get('stage') == 'done' and data.get('offline') is True and data.get('dpkg_clean') is True
                           and all(vm.report.get(key) is True for key in
                                   {'pair':('coco_passed', 'tinglan_passed', 'coexistence_passed'),
                                    'coco':('coco_passed',), 'tinglan':('tinglan_passed',)}[scenario]))


def install_and_measure(vm, secret):
    import run
    from performance_beta2 import login

    identity(vm)
    require(ci_only() and vm.firmware == 'bios' and vm.size == (1280, 800) and not vm.flags
            and not any(value for key, value in vars(vm).items() if key.endswith('_check') and key != 'tinglan_check')
            and re.fullmatch('[abcdefghjkmnpqrstuvwx23456789]{20}', secret), 'wrong test environment')
    for name in ('live', 'installed'):
        require(json.loads((vm.out / (name + '-media.json')).read_bytes())['network'] == 'none', 'expected offline install')
    stage(vm, 'fresh_shutdown')
    run.normal_power(vm, 'shutdown')
    stage(vm, 'offline_fixture')
    prepare(vm)
    vm.flags = ['-smbios', SMBIOS, '-audiodev', 'none,id=silent', '-device', 'intel-hda',
                '-device', 'hda-output,audiodev=silent']
    stage(vm, 'offline_login')
    vm.boot('tinglan')
    args = vm.proc.args
    require(args[args.index('-nic')+1] == 'none' and SMBIOS in args and 'hda-output,audiodev=silent' in args,
            'unexpected virtual hardware')
    login(vm, secret)
    if vm.report['scenario'] in ('pair', 'coco'):
        coco_probe.authorize(vm, secret)
        coco_probe.observe_feedback(vm)
    stage(vm, 'offline_measurement')
    wait_done(vm, secret)
    stage(vm, 'guest_shutdown')
    vm.call('system_powerdown')
    require(vm.proc.wait(timeout=145) == 0, 'guest shutdown failed')
    vm.stream.close()
    vm.sock.close()
    stage(vm, 'disk_readback')
    inspect(vm)
    stage(vm, 'verified' if vm.report['passed'] else 'guest_failed')
    require(vm.report['passed'], 'incomplete comparison')


def main(root, memory, mode, scenario):
    import run

    require(ci_only(), 'GitHub KVM only')
    media = root / 'media'
    report_path = root / 'report/report.json'
    report = candidate(media, memory, mode, scenario)
    report['stage'] = 'local_verification'
    coco_probe.write_report(report_path, report)
    deb = root / 'coco.deb'
    if scenario in ('pair', 'coco'):
        coco_guest.verify_deb(deb)
    iso = run.verified_iso(media)
    require(iso.name == 'ming-os-27.0.0-rc.3-amd64.iso', 'wrong filename')
    with tempfile.TemporaryDirectory(prefix='ming27-', dir='/tmp') as directory:
        work = Path(directory)
        out = work / 'private'
        out.mkdir()
        shutil.copyfile(media / 'build.json', out / 'build.json')
        vm = run.VM(work, out, 'bios', memory)
        vm.tinglan_check = mode
        vm.deb, vm.report, vm.report_path = deb, report, report_path
        vm.interaction_check = vm.metrics = vm.extended = vm.observe_display = False
        try:
            stage(vm, 'clean_install')
            run.exercise(vm, iso, 1)
            require(report['passed'], 'missing test result')
        finally:
            vm.stop()
            coco_probe.write_report(report_path, report)


if __name__ == '__main__':
    try:
        main(Path(sys.argv[1]), int(sys.argv[2]), sys.argv[3], sys.argv[4])
    except Exception as exc:
        print('Tinglan offline probe stopped:', type(exc).__name__, flush=True)
        raise SystemExit(1) from None
