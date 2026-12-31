"""Install a pinned ISO and run a private ordinary-user window probe on real KVM."""
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
from time import monotonic, sleep
from unittest.mock import patch

from PIL import Image

HERE = Path(__file__).resolve().parent
VM = HERE.parents[1] / 'vm27'
sys.path.insert(0, str(VM))
import ab_probe
import run
from owner_probe import login, private_network
from update_fixture import appliance, identity, require
from workspace_probe import verify_oobe
from initial_owner import bind_fixture, path_for, username
from contract import CYCLES, ICON, KINDS, MODES, OUT, OVERLAY, ROOT, ROI, SIZE, pin, summarize

ENTRY = '/etc/xdg/autostart/ming-qa-window2701.desktop'
APP = '/usr/share/applications/ming-qa-window2701.desktop'
UNIT = '/etc/systemd/system/ming-qa-window2701.service'
LINK = '/etc/systemd/system/multi-user.target.wants/ming-qa-window2701.service'


def ci_only():
    return (__debug__ and sys.platform == 'linux' and os.geteuid() == 0
            and os.environ.get('GITHUB_ACTIONS') == os.environ.get('CI') == 'true'
            and os.environ.get('GITHUB_REPOSITORY') == 'bzm2008/ming-os'
            and os.environ.get('GITHUB_REF') == 'refs/heads/codex/ming-os-27-0-1'
            and os.environ.get('RUNNER_ENVIRONMENT') == 'github-hosted'
            and Path('/dev/kvm').is_char_device() and private_network())


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def save(vm, stage):
    vm.report['stage'] = stage
    tmp = vm.evidence / 'report.tmp'
    tmp.write_text(json.dumps(vm.report, indent=2))
    tmp.replace(vm.evidence / 'report.json')
    print(vm.report['side'], stage, flush=True)


def bound(vm, phase):
    build = identity(vm)
    require(ci_only() and phase in ('installed', 'ab') and vm.ab_check == 'window2701'
            and vm.memory in (2048, 4096) and vm.size == SIZE
            and vm.firmware in ('bios', 'uefi') and not any((vm.metrics, vm.extended, vm.observe_display))
            and build['build_id'] == vm.report['build_id'] and build['iso_sha256'] == vm.report['iso_sha256'], 'VM identity')
    flags = [] if vm.firmware == 'bios' else [
        '-drive', 'if=pflash,format=raw,unit=0,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd',
        '-drive', f'if=pflash,format=raw,unit=1,file={vm.work}/nvram.fd']
    args = ['qemu-system-x86_64', '-machine', 'q35,accel=kvm', '-cpu', 'host', '-m', str(vm.memory), '-smp', '4',
            '-vga', 'std', '-display', 'none', '-nic', 'none', '-no-reboot', '-device', 'qemu-xhci', '-device',
            'usb-tablet', '-qmp', f'unix:{vm.monitor},server=on,wait=off', '-drive',
            f'file={vm.disk},if=virtio,format=qcow2', '-serial', f'file:{vm.work}/{phase}.serial', *flags]
    if phase == 'ab':
        args.extend(['-smbios', 'type=1,manufacturer=QEMU,product=MingQAApps'])
    expected = {'phase': phase, 'firmware': vm.firmware, 'memory_mib': vm.memory, 'network': 'none',
                'drives': [{'name': 'disposable.qcow2', 'type': 'qcow2', 'readonly': False}]}
    require(vm.proc.args == args + ['-boot', 'order=c'] and vm.flags == flags
            and json.loads((vm.out / (phase + '-media.json')).read_bytes()) == expected
            and json.loads((vm.out / 'live-media.json').read_bytes())['network'] == 'none'
            and json.loads((vm.out / 'wizard.json').read_bytes())['blank_disk_only'] is True
            and vm.call('query-kvm')['enabled'] is True, 'unverified VM hardware')
    vm.alive()


def prepare(vm):
    out=path_for(vm,OUT)
    with appliance(vm, False) as (g, build):
        verify_oobe(g,vm)
        for path in (str(ROOT), str(out), APP, ENTRY, UNIT, LINK):
            parent = str(Path(path).parent)
            require(not g.exists(path) and not g.is_symlink(path) and g.realpath(parent) == parent, 'fixture path')
        vm.report['overlay_files'] = {}
        if vm.report['side'] == 'overlay':
            manifest = json.loads((vm.overlay / 'manifest.json').read_bytes())
            require(manifest['source_commit'] == vm.report['qa_commit'] and set(manifest['sha256']) == set(OVERLAY), 'overlay manifest')
            for name, destination in OVERLAY.items():
                src = vm.overlay / name
                require(src.resolve() == src and src.is_file() and 0 < src.stat().st_size <= 8*1024**2
                        and g.is_file(destination) and g.realpath(destination) == destination, 'overlay target')
                raw = src.read_bytes()
                require(sha(raw) == manifest['sha256'][name], 'overlay hash')
                vm.report['overlay_files'][destination] = {'before': sha(g.read_file(destination)), 'after': sha(raw)}
                g.write(destination, raw)
                require(sha(g.read_file(destination)) == sha(raw), 'overlay readback')
        vm.report['installed_wm_sha256'] = sha(g.read_file('/usr/bin/ming-wm'))
        g.mkdir_mode(str(ROOT), 0o755)
        for file in ('workspace_guest.py', 'contract.py', 'guest.py'):
            target = str(ROOT / file)
            g.write(target, bind_fixture(vm, ((VM if file == 'workspace_guest.py' else HERE) / file).read_bytes()))
            g.chmod(0o644, target)
        # A bright, unambiguous fixture icon can be found in the actual Dock.
        icon = io.BytesIO()
        Image.new('RGB', (32, 32), ICON).save(icon, format='PNG')
        g.write(str(ROOT / 'motion.png'), icon.getvalue())
        g.chmod(0o644, str(ROOT / 'motion.png'))
        command = f'/usr/bin/python3 -IB {ROOT}/guest.py {build["source_commit"]} {vm.report["side"]}'
        g.write(APP, (f'[Desktop Entry]\nType=Application\nName=Motion QA Fixture\nStartupWMClass=ming-qa-window2701\n'
                      f'Exec=/usr/bin/true\nIcon={ROOT}/motion.png\nCategories=Utility;\n').encode())
        g.write(ENTRY, (f'[Desktop Entry]\nType=Application\nOnlyShowIn=Ming;\nName=Motion QA runner\nExec={command}\n').encode())
        # Export exclusively a fixed completion marker. No guest output, files,
        # login screenshots or credentials are passed through the serial channel.
        g.write(UNIT, f'''[Unit]
Description=Disposable window motion completion marker
ConditionVirtualization=vm
After=local-fs.target
[Service]
Type=simple
User={username(vm)}
ExecStart=/bin/sh -c 'until test -f {out}/done; do sleep 1; done; echo MING_WINDOW2701_DONE!'
RuntimeMaxSec=440
NoNewPrivileges=yes
StandardInput=null
StandardOutput=file:/dev/ttyS0
StandardError=null
'''.encode())
        for path in (APP, ENTRY, UNIT):
            g.chmod(0o644, path)
        g.ln_s('../' + Path(UNIT).name, LINK)


def read(g, path, maximum):
    require(g.is_file(str(path)) and g.realpath(str(path)) == str(path) and 0 < g.filesize(str(path)) <= maximum,
            'guest evidence bounds')
    return g.read_file(str(path))


def readback(vm, complete):
    out=path_for(vm,OUT)
    with appliance(vm, True) as (g, _):
        verify_oobe(g,vm)
        if g.is_file(str(out / 'report.json')):
            data = json.loads(read(g, out / 'report.json', 2*1024**2))
            require(set(data) <= {'accepted', 'rows', 'checks', 'clips', 'wm_binary_sha256', 'default_preferences',
                                  'summary', 'error_type', 'dock_clips'} and len(data['rows']) <= sum(CYCLES.values())*len(KINDS), 'report shape')
            for row in data['rows']:
                require(row['mode'] in MODES and row['kind'] in KINDS and type(row['cycle']) is int
                        and 0 <= row['cycle'] < CYCLES[row['mode']] and 1 <= row['sample_count'] <= 60, 'motion row')
            vm.report['desktop'] = data
            for key, clip in data['clips'].items():
                require(key in {f'{mode}-{kind}' for mode in MODES for kind in KINDS}
                        and 3 <= clip['frames'] <= 62 and len(clip['timestamps_ms']) == clip['frames'], 'clip receipt')
                folder = vm.evidence / key
                folder.mkdir()
                for index in range(clip['frames']):
                    raw = read(g, out / key / f'{index:03d}.png', 2*1024**2)
                    image = Image.open(io.BytesIO(raw))
                    require(image.size == (ROI[2]-ROI[0], ROI[3]-ROI[1]), 'crop dimensions')
                    clean = Image.frombytes('RGB', image.size, image.convert('RGB').tobytes())
                    clean.save(folder / f'{index:03d}.png')
                (folder / 'timestamps-ms.json').write_text(json.dumps(clip['timestamps_ms']))
            for mode in data['dock_clips']:
                require(mode in MODES, 'dock clip identity')
                raw = read(g, out / f'dock-target-{mode}.png', 2*1024**2)
                image = Image.open(io.BytesIO(raw))
                require(image.size == (SIZE[0], SIZE[1]-712), 'dock crop dimensions')
                Image.frombytes('RGB', image.size, image.convert('RGB').tobytes()).save(vm.evidence / f'dock-target-{mode}.png')
            save(vm, 'readback')
            require(complete and data['accepted'] and data['checks']['default_settings_restored']
                    and data['wm_binary_sha256'] == vm.report['installed_wm_sha256']
                    and data['summary'] == summarize(data['rows']), 'incomplete window motion run')
            vm.report.update(passed=True, oobe_preserved=True)
            save(vm, 'finished')
        else:
            raise RuntimeError('no window report')


def exercise(vm, secret):
    bound(vm, 'installed')
    save(vm, 'first-installed-login')
    run.normal_power(vm, 'shutdown')
    prepare(vm)
    save(vm, 'probe-boot')
    vm.boot('ab')
    bound(vm, 'ab')
    login(vm, secret)
    save(vm, 'observing')
    deadline = monotonic() + 350
    complete = False
    pending = b''
    with (vm.work / 'ab.serial').open('rb') as serial:
        while monotonic() < deadline:
            vm.alive()
            pending = pending[-48:] + serial.read(65536)
            if b'MING_WINDOW2701_DONE!' in pending:
                complete = True
                break
            sleep(.25)
    bound(vm, 'ab')
    save(vm, 'poweroff')
    if complete:
        run.normal_power(vm, 'shutdown')
    else:
        vm.call('system_powerdown')
        require(vm.proc.wait(timeout=155) == 0, 'guest shutdown failed')
        vm.stream.close()
        vm.sock.close()
    vm.report['clean_shutdown'] = True
    readback(vm, complete)


def main(folder, memory, firmware):
    require(ci_only() and memory in (2048, 4096) and firmware in ('bios', 'uefi'), 'isolated KVM only')
    pins = pin((HERE / 'request').read_text())
    commit = os.environ['GITHUB_SHA']
    require(re.fullmatch('[0-9a-f]{40}', commit), 'QA source identity')
    failed = False
    for side, (run_id, revision, digest, bytes_) in pins.items():
        media = folder / ('window-' + ('baseline' if side == 'overlay' else side))
        build = json.loads((media / 'build.json').read_bytes())
        require((revision, digest, bytes_) == (build['source_commit'], build['iso_sha256'], build['iso_size'])
                and build['profile'] == 'release-candidate' and build['release_eligible'] is True, 'unmatched ISO')
        os.environ['CANDIDATE_SHA'] = revision
        iso = run.verified_iso(media)
        with tempfile.TemporaryDirectory(prefix='ming27-', dir='/tmp') as directory:
            work = Path(directory)
            private = work / 'private'
            private.mkdir(mode=0o700)
            shutil.copyfile(media / 'build.json', private / 'build.json')
            vm = run.VM(work, private, firmware, memory)
            vm.ab_check = 'window2701'
            vm.metrics = vm.extended = vm.interaction_check = vm.observe_display = False
            vm.performance_check = None
            vm.overlay = folder / 'overlay'
            vm.evidence = folder / 'window-results' / side
            vm.evidence.mkdir(parents=True)
            vm.report = dict(side=side, firmware=firmware, memory_mib=memory, graphics='std VGA KVM', network='none',
                             resolution=SIZE, iso_run=run_id, iso_size=bytes_, iso_sha256=digest, source_commit=revision,
                             build_id=build['build_id'], version=build['version'], qa_commit=commit, passed=False,
                             native_product=(side != 'overlay'))
            try:
                save(vm, 'install')
                with patch.object(ab_probe, 'exercise_apps', exercise):
                    run.exercise(vm, iso, 1)
                require(vm.report['passed'], 'window QA failed')
            except Exception as error:
                vm.report['failure_type'] = type(error).__name__
                save(vm, vm.report['stage'])
                failed = True
            finally:
                vm.stop()
    require(not failed, 'window VM test incomplete')


if __name__ == '__main__':
    try:
        require(len(sys.argv) == 4, 'runner temp, memory, firmware')
        main(Path(sys.argv[1]).resolve(), int(sys.argv[2]), sys.argv[3])
    except Exception as exc:
        print('Window VM lab stopped:', type(exc).__name__, flush=True)
        raise SystemExit(1) from None
