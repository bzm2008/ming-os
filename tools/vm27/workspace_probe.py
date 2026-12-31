"""RC3 installed workspace acceptance on dedicated, offline KVM disks."""
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

from PIL import Image

import workspace_guest as guest
from owner_probe import ci_only, login
from update_fixture import appliance, identity, require

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PIN = HERE / 'workspace-candidate'
VERSION = '27.0.0-rc.3'
DMI = 'type=1,manufacturer=QEMU,product=' + guest.DMI
ENTRY = '/etc/xdg/autostart/ming-qa-workspace.desktop'
UNIT = '/etc/systemd/system/ming-qa-workspace-relay.service'
LINK = '/etc/systemd/system/multi-user.target.wants/ming-qa-workspace-relay.service'
SOURCES = {'workspace_guest.py': HERE / 'workspace_guest.py',
           'papyrus.py': ROOT / 'tools/qa/papyrus27/guest.py',
           'workflow.py': ROOT / 'tools/qa/workflow27/guest.py'}
PAPYRUS_HASHES = {'documents.py': '/usr/share/ming-papyrus/workbench/documents.py',
                  'documents_ui.py': '/usr/share/ming-papyrus/workbench/documents_ui.py',
                  'ui.py': '/usr/share/ming-papyrus/workbench/ui.py'}
EXTENSION = '/usr/share/mozilla/extensions/{ec8030f7-c20a-464f-9b0e-13a3a9e97384}/ming-browser@ming-os.xpi'
WORKFLOW_LIMITS = ['HTTPS selection click', 'Scallion', 'manual approval or saving', 'physical hardware']
PHASES = {'papyrus': ('check_installed', 'prepare_odt', 'papyrus_launch', 'writer', 'edit', 'readback',
                      'screenshot', 'pdf', 'ocr', 'passed'),
          'workflow': ('installed', 'system_extension', 'native_handoff', 'first_preview', 'single_instance', 'second_identity', 'second_preview', 'close_test_processes', 'profile_cleanup', 'passed')}
PROOFS = {'papyrus': {'writer.png': ('writer_png_sha256', 'PAPYRUSVERIFIED')},
          'workflow': {'first.png': ('first_sha256', 'ALPINE'), 'second.png': ('second_sha256', 'FOREST')}}
HEX = re.compile('[0-9a-f]{64}')


def candidate(pin, build, sha, memory):
    require(re.fullmatch(r'[1-9][0-9]{5,15} [0-9a-f]{40} [0-9a-f]{64} [1-9][0-9]{8,9}\n?', pin)
            and memory in (2048, 4096), 'invalid candidate pin')
    run_id, commit, digest, size = pin.split()
    require(commit == sha == build['source_commit'] and digest == build['iso_sha256']
            and type(build['iso_size']) is int and build['iso_size'] == int(size)
            and build['version'] == VERSION and build['architecture'] == 'amd64'
            and build['profile'] == 'beta-candidate' and build['release_eligible'] is True
            and re.fullmatch('2700-rc3-' + commit[:12] + r'-[0-9]{8}T[0-9]{6}Z', build['build_id']),
            'candidate mismatch')
    return dict(schema=1, iso_run=run_id, source_commit=commit, iso_sha256=digest, iso_size=int(size),
                build_id=build['build_id'], version=VERSION, architecture='amd64', firmware='bios',
                memory_mib=memory, network='none', disk_gib=48, production_component_overlay=False,
                passed=False, stage='media', events=[], results={})


def save(vm, stage):
    vm.report['stage'] = stage
    temp = vm.report_path.with_suffix('.tmp')
    temp.write_text(json.dumps(vm.report, indent=2) + '\n')
    temp.replace(vm.report_path)
    print('Workspace acceptance:', stage, flush=True)


def bound(vm, phase):
    build = identity(vm)
    require(ci_only() and phase in ('installed', 'workspace') and vm.workspace_check is True
            and vm.memory == vm.report['memory_mib'] in (2048, 4096) and vm.size == (1280, 800)
            and vm.firmware == 'bios' and not any((vm.flags, vm.metrics, vm.extended, vm.observe_display))
            and not any(v for k, v in vars(vm).items() if k.endswith('_check') and k != 'workspace_check')
            and build['build_id'] == vm.report['build_id'] and build['iso_sha256'] == vm.report['iso_sha256'],
            'incorrect guest')
    args = ['qemu-system-x86_64', '-machine', 'q35,accel=kvm', '-cpu', 'host', '-m', str(vm.memory),
            '-smp', '4', '-vga', 'std', '-display', 'none', '-nic', 'none', '-no-reboot',
            '-device', 'qemu-xhci', '-device', 'usb-tablet', '-qmp', f'unix:{vm.work}/qmp,server=on,wait=off',
            '-drive', f'file={vm.disk},if=virtio,format=qcow2', '-serial', f'file:{vm.work}/{phase}.serial']
    if phase == 'workspace':
        args.extend(['-smbios', DMI])
    record = json.loads((vm.out / f'{phase}-media.json').read_bytes())
    require(vm.proc.args == args + ['-boot', 'order=c'] and record == dict(
                phase=phase, firmware='bios', memory_mib=vm.memory, network='none',
                drives=[dict(name='disposable.qcow2', type='qcow2', readonly=False)])
            and json.loads((vm.out / 'live-media.json').read_bytes())['network'] == 'none'
            and json.loads((vm.out / 'wizard.json').read_bytes())['blank_disk_only'] is True,
            'unexpected guest arguments')
    vm.alive()


def verify_oobe(g, vm=None):
    # The appliance already checks the persistent owner completion marker.
    home = Path('/home/ming') if getattr(vm,'fresh_owner',False) else guest.HOME
    path = str(home / '.config/ming/settings.json')
    require(g.realpath(path) == path and g.is_file(path) and 0 < g.filesize(path) <= 1024**2
            and json.loads(g.read_file(path))['oobe']['completed'] is True, 'missing setup completion')


def prepare(vm):
    require(ci_only(), 'CI only')
    with appliance(vm, False) as (g, build):
        verify_oobe(g)
        paths = (str(guest.ROOT), ENTRY, UNIT, LINK,
                 *(str(guest.CACHE / f'ming-{name}-vm') for name in guest.PROBES))
        for path in paths:
            require(not g.exists(path) and not g.is_symlink(path)
                    and g.realpath(str(Path(path).parent)) == str(Path(path).parent), 'unexpected existing fixture')
        g.mkdir(str(guest.ROOT))
        g.chmod(0o755, str(guest.ROOT))
        for name, source in SOURCES.items():
            path = str(guest.ROOT / name)
            g.write(path, source.read_bytes())
            g.chmod(0o644, path)
        command = f'/usr/bin/python3 -IB {guest.PROGRAM} {build["source_commit"]}'
        g.write(ENTRY, ('[Desktop Entry]\nType=Application\nOnlyShowIn=Ming;\n'
                        'Name=Offline workspace acceptance\nExec=' + command + '\n').encode())
        # The progress-only service runs as mingtester, reads no credential,
        # cannot accept arbitrary commands and has no application privileges.
        g.write(UNIT, f'''[Unit]
Description=Disposable workspace progress relay
ConditionVirtualization=vm
After=local-fs.target
Before=display-manager.service
[Service]
Type=simple
User=mingtester
RuntimeDirectory=ming-qa-workspace
RuntimeDirectoryMode=0700
ExecStart={command} relay
RuntimeMaxSec=850
NoNewPrivileges=yes
StandardInput=null
StandardOutput=file:/dev/ttyS0
StandardError=null
'''.encode())
        for path in (ENTRY, UNIT):
            g.chmod(0o644, path)
        g.ln_s('../' + Path(UNIT).name, LINK)


def valid_event(index, value):
    ordered = ('session', 'papyrus-start', tuple('papyrus-' + s for s in guest.STATUS),
               'workflow-start', tuple('workflow-' + s for s in guest.STATUS), 'done')
    return index < len(ordered) and value in (ordered[index] if isinstance(ordered[index], tuple) else (ordered[index],))


def observe(vm):
    """Read fixed enum progress only, with separate scenario deadlines."""
    deadlines = (90, 25, guest.PROBES['papyrus'] + 25, 25, guest.PROBES['workflow'] + 25, 20)
    path = vm.work / 'workspace.serial'
    with path.open('rb') as stream:
        pending = b''
        for index, seconds in enumerate(deadlines):
            deadline = time.monotonic() + seconds
            while True:
                vm.alive()
                chunk = stream.read(65536)
                pending += chunk
                match = re.search(rb'MING_WORKSPACE:([a-z-]{1,32});', pending)
                if match:
                    pending = pending[match.end():]
                    value = match[1].decode('ascii')
                    require(valid_event(index, value), 'unexpected progress sequence')
                    vm.report['events'].append(value)
                    save(vm, value)
                    break
                pending = pending[-100:]
                require(time.monotonic() < deadline, 'workspace progress timeout')
                time.sleep(.25)


def scalar(value, kind):
    if kind == 'bool':
        return type(value) is bool
    if kind == 'digest':
        return type(value) is str and bool(HEX.fullmatch(value))
    if kind == 'integer':
        return type(value) is int and 0 <= value < 10**9
    return False


def validated(name, raw, sha, memory):
    """Reject any surprise fields and return only bounded, reviewed values."""
    common = {'schema', 'passed', 'source_commit', 'product', 'phase', 'exception_type'}
    p_flags = ('offline', 'ordinary_before', 'ordinary_after', 'odt_source_preserved', 'restored',
               'incremental_note', 'ocr_english_token')
    p_numbers = ('memory_kib', 'papyrus_to_writer_ms', 'writer_rss_highwater_kib', 'available_after_save_kib', 'pdf_pages')
    p_hashes = (*PAPYRUS_HASHES, 'writer_png_sha256', 'edited_sha256')
    w_flags = ('ordinary_offline_before', 'ordinary_offline_after', 'firefox_active', 'first_verified',
               'second_verified', 'same_window', 'no_automatic_files')
    w_hashes = ('extension_sha256', 'first_sha256', 'second_sha256')
    flags, numbers, hashes, literal = ((p_flags, p_numbers, p_hashes, {}) if name == 'papyrus' else
        (w_flags, (), w_hashes, {'input': 'synthetic citation envelopes', 'not_tested': WORKFLOW_LIMITS,
                                 'extension_version': '0.7.7'}))
    require(type(raw) is dict and set(raw) <= common | set(flags) | set(numbers) | set(hashes) | set(literal)
            and type(raw.get('schema')) is int and raw['schema'] == 1 and type(raw.get('passed')) is bool
            and raw.get('source_commit') == sha and raw.get('product') == guest.DMI
            and raw.get('phase') in PHASES[name], 'invalid guest report')
    if 'exception_type' in raw:
        # Exception class names only, and deliberately don't export unknown text.
        allowed = ('RuntimeError', 'TimeoutError', 'ValueError', 'FileNotFoundError', 'PermissionError',
                   'CalledProcessError', 'TimeoutExpired', 'AssertionError', 'KeyError', 'OSError',
                   'AttributeError', 'ImportError', 'ModuleNotFoundError', 'TypeError', 'Error')
        raw = dict(raw, exception_type=raw['exception_type'] if raw['exception_type'] in allowed else 'other')
    for fields, kind in ((flags, 'bool'), (numbers, 'integer'), (hashes, 'digest')):
        require(all(field not in raw or scalar(raw[field], kind) for field in fields), 'invalid measurement')
    require(all(key not in raw or raw[key] == value for key, value in literal.items()), 'invalid fixed metadata')
    if name == 'papyrus':
        require(memory * 1024 * .8 <= raw.get('memory_kib', 0) <= memory * 1024, 'incorrect guest memory')
        if 'available_after_save_kib' in raw:
            require(0 < raw['available_after_save_kib'] <= raw['memory_kib'], 'invalid available memory')
    if raw['passed']:
        require(raw['phase'] == 'passed' and 'exception_type' not in raw
                and all(raw.get(field) is True for field in flags)
                and all(field in raw for field in (*numbers, *hashes, *literal)), 'incomplete successful report')
        if name == 'papyrus':
            require(raw['pdf_pages'] == 3 and 0 < raw['papyrus_to_writer_ms'] <= 120000
                    and 0 < raw['writer_rss_highwater_kib'] <= raw['memory_kib'], 'invalid office result')
        else:
            require(raw['first_sha256'] != raw['second_sha256'], 'workflow previews must be distinct')
    return raw


def read(g, path, limit):
    require(g.realpath(path) == path and g.is_file(path) and not g.is_symlink(path)
            and 0 < g.filesize(path) <= limit, 'missing or invalid bounded result')
    return g.read_file(path)


def screenshot(g, path, digest, marker, scratch):
    raw = read(g, path, 8 * 1024**2)
    require(hashlib.sha256(raw).hexdigest() == digest, 'screenshot hash mismatch')
    with Image.open(io.BytesIO(raw)) as im:
        require(im.format == 'PNG' and 400 <= im.width <= 1280 and 220 <= im.height <= 800,
                'unexpected screenshot format or bounds')
        im.load()
        # Re-encode to strip all arbitrary metadata. No raw guest file is exported.
        checked = scratch / 'checked.png'
        im.convert('RGB').save(checked, format='PNG')
    text = subprocess.check_output(['tesseract', str(checked), 'stdout', '-l', 'eng', '--psm', '11'],
                                   stderr=subprocess.DEVNULL, timeout=18, universal_newlines=True)
    require(marker in re.sub('[^A-Z]', '', text.upper()), 'missing expected synthetic screenshot marker')
    return checked.read_bytes()


def inspect(vm):
    with appliance(vm, True) as (g, build):
        verify_oobe(g)
        for name in guest.PROBES:
            state = vm.report['results'][name] = {'valid': False, 'passed': False}
            prefix = name + '-'
            outcomes = {prefix + status for status in guest.STATUS}
            status = next((event[len(prefix):] for event in vm.report['events']
                           if event.startswith(prefix) and event in outcomes), 'missing')
            state['execution'] = status
            if status in ('missing', 'skipped'):
                continue
            path = str(guest.CACHE / f'ming-{name}-vm')
            try:
                data = validated(name, json.loads(read(g, path + '/report.json', 16384)),
                                 build['source_commit'], vm.memory)
                # Independently tie reported package-file hashes to this installed disk.
                installed = PAPYRUS_HASHES if name == 'papyrus' else {'extension_sha256': EXTENSION}
                for key, target in installed.items():
                    if key in data:
                        require(g.realpath(target) == target and g.is_file(target)
                                and g.checksum('sha256', target) == data[key], 'installed file differs')
                state.update(valid=True, report=data)
                if status != 'pass' or not data['passed']:
                    continue
                proofs = {}
                with tempfile.TemporaryDirectory(dir=vm.work) as temp:
                    for filename, (field, marker) in PROOFS[name].items():
                        proof = screenshot(g, path + '/' + filename, data[field], marker, Path(temp))
                        proofs[name + '-' + filename] = proof
                for filename, proof in proofs.items():
                    (vm.report_path.parent / filename).write_bytes(proof)
                state['synthetic_images'] = {filename: hashlib.sha256(proof).hexdigest()
                                             for filename, proof in proofs.items()}
                state['passed'] = True
            except (OSError, ValueError, RuntimeError, KeyError, TypeError, subprocess.SubprocessError) as error:
                state['readback_error'] = type(error).__name__
    vm.report['passed'] = vm.report['events'][-1:] == ['done'] and all(
        result['passed'] for result in vm.report['results'].values())


def exercise_workspace(vm, secret):
    import run
    bound(vm, 'installed')
    save(vm, 'installed_oobe_complete')
    run.normal_power(vm, 'shutdown')
    save(vm, 'first_shutdown')
    prepare(vm)
    save(vm, 'test_programs_only')
    vm.boot('workspace')
    bound(vm, 'workspace')
    login(vm, secret)
    save(vm, 'ordinary_login')
    try:
        observe(vm)
    finally:
        # Use the normal desktop power confirmation and the corresponding
        # clean guest-shutdown QMP event. ACPI power-button handling can ask
        # for confirmation or ignore the press under a normal user profile.
        if vm.proc.poll() is None:
            run.normal_power(vm, 'shutdown')
            vm.report['guest_shutdown'] = True
        require(vm.report.get('guest_shutdown') is True, 'guest shutdown not verified')
        save(vm, 'disk_readback')
        inspect(vm)
        save(vm, 'verified' if vm.report['passed'] else 'guest_failed')
    require(vm.report['passed'], 'workspace acceptance incomplete')


def main(folder, memory):
    import run
    require(ci_only(), 'RC3 GitHub KVM isolated runner only')
    media = folder / 'media'
    output = folder / 'workspace-report'
    require(media.resolve() == media and (media / 'build.json').is_file()
            and not (media / 'build.json').is_symlink() and not PIN.is_symlink()
            and output.resolve() == output and output.is_dir(), 'invalid local input')
    report = candidate(PIN.read_text(), json.loads((media / 'build.json').read_bytes()),
                       os.environ['CANDIDATE_SHA'], memory)
    iso = run.verified_iso(media)
    require(iso.name == f'ming-os-{VERSION}-amd64.iso', 'incorrect ISO filename')
    with tempfile.TemporaryDirectory(prefix='ming27-', dir='/tmp') as temp:
        work = Path(temp)
        private = work / 'private'
        private.mkdir(mode=0o700)
        shutil.copyfile(media / 'build.json', private / 'build.json')
        vm = run.VM(work, private, 'bios', memory)
        vm.workspace_check = True
        vm.metrics = vm.extended = vm.interaction_check = vm.observe_display = False
        vm.report, vm.report_path = report, output / 'report.json'
        try:
            save(vm, 'clean_install')
            run.exercise(vm, iso, 1)
            require(report['passed'], 'missing acceptance result')
        finally:
            vm.stop()


if __name__ == '__main__':
    try:
        require(len(sys.argv) == 3, 'expected runner folder and memory')
        main(Path(sys.argv[1]).resolve(), int(sys.argv[2]))
    except Exception as error:
        print('Workspace probe stopped:', type(error).__name__, flush=True)
        raise SystemExit(1) from None
