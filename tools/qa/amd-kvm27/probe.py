"""Frozen RC2 media AMD-host KVM compatibility experiment for hosted CI only."""
import argparse
import json
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import subprocess
import sys
import time
from types import SimpleNamespace
from unittest.mock import patch


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
VM27 = ROOT / 'tools/vm27'
CANDIDATE = (
    '52137395155', 'a7f9e8b49d0be2a2066ae8d1f707f8657c6efc17',
    '596f7840321e04a463871c62c1b099bab5bf4feff35291be9152a9e26f1cebe2',
    '1859129344',
)
BRANCH = 'refs/heads/codex/ming-os-27-rc2'
REPOSITORY = 'bzm2008/ming-os'
MODELS = {
    'amd-fx': ('Opteron_G4-v1,svm=off,fma4=off,xop=off', 'bios', 4096),
    'amd-piledriver': ('Opteron_G5-v1,svm=off,fma4=off,xop=off,tbm=off', 'uefi', 2048),
}
HOST_REQUIRED = frozenset('lm nx pni cx16 lahf_lm sse2 ssse3 sse4a sse4_1 sse4_2 avx xsave popcnt aes'.split())
GUEST_ABSENT = frozenset('xsaveopt svm fma4 xop tbm'.split())
PHASES = ('live', 'installed', 'compat-hardware')
GUEST_FLAG_ALLOWLIST = frozenset('lm svm sse2 pni cx16 lahf_lm nx ssse3 sse4a sse4_1 sse4_2 avx avx2 fma fma4 f16c xop tbm popcnt bmi1 bmi2 aes xsave xsaveopt'.split())
GUEST_FIELDS = frozenset(('phase cores amd_vendor cpu_family long_mode nx pni cx16 lahf_lm sse2 ssse3 sse4a '
                         'sse4_1 sse4_2 avx avx2 fma fma4 f16c xop tbm popcnt bmi1 bmi2 aes xsave '
                         'xsaveopt private_dhcp default_route netdev detached cairo render_node drm compat '
                         'mesa_software frames_lower_bound browser_signal elapsed_ms browser_window_closed '
                         'browser_exit_code efi memory_kib radeon_module_available amdgpu_module_available '
                         'radeon_firmware_present amdgpu_firmware_present radeon_loaded amdgpu_loaded '
                         'virtual_graphics_driver virtio_gpu_bound virgl_renderer native_1280x800 flags_per_vcpu').split())


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def write(path, info):
    path.write_text(json.dumps(info, indent=2) + '\n')


def request_identity(request, candidate):
    request_text = request.read_text()
    candidate_text = candidate.read_text()
    require(request_text == ' '.join(CANDIDATE) + '\n', 'wrong lab request')
    require(candidate_text in (' '.join(CANDIDATE) + '\n',
                               ' '.join(CANDIDATE) + ' full\n',
                               ' '.join(CANDIDATE) + ' short\n'),
            'lab request does not match the frozen compatibility candidate')
    return dict(zip(('run_id', 'source_commit', 'iso_sha256', 'iso_size'),
                    (*CANDIDATE[:3], int(CANDIDATE[3]))))


def ci_identity():
    wanted = dict(CI='true', GITHUB_ACTIONS='true', GITHUB_REPOSITORY=REPOSITORY,
                  GITHUB_REF=BRANCH, GITHUB_EVENT_NAME='push', RUNNER_OS='Linux',
                  RUNNER_ARCH='X64', RUNNER_ENVIRONMENT='github-hosted')
    require(sys.platform == 'linux' and all(os.environ.get(k) == v for k, v in wanted.items()),
            'expected the designated GitHub-hosted push job')
    return request_identity(HERE / 'request', VM27 / 'compat-candidate')


def cpu_records(text):
    records = []
    for block in text.strip().split('\n\n'):
        row = {key.strip(): value.strip() for key, value in
               (line.split(':', 1) for line in block.splitlines() if ':' in line)}
        if 'processor' in row:
            records.append(row)
    return records


def host_observation(content):
    records = cpu_records(content)
    if not records or any(row.get('vendor_id') != 'AuthenticAMD' for row in records):
        return {'status': 'unavailable', 'reason': 'runner-is-not-confirmed-amd'}
    names = {row.get('model name', '') for row in records}
    name = next(iter(names)) if len(names) == 1 else ''
    # Only a publicly identifiable CPU product name is retained (never the
    # raw cpuinfo, hardware IDs, hostnames or the full flag list).
    if not re.fullmatch(r'AMD [A-Za-z0-9][A-Za-z0-9 ()+._-]{0,119}', name):
        return {'status': 'unavailable', 'reason': 'runner-model-is-unknown',
                'runner_cpu_vendor': 'AuthenticAMD'}
    info = {'runner_cpu_vendor': 'AuthenticAMD', 'runner_cpu_model': name}
    common = set.intersection(*(set(row.get('flags', '').split()) for row in records))
    support = {
        'amd-fx': HOST_REQUIRED <= common,
        'amd-piledriver': HOST_REQUIRED | {'fma', 'f16c'} <= common,
    }
    return dict(info, status='eligible' if any(support.values()) else 'unavailable',
                reason='native-feature-check', model_native_flags=support)


def host_gate():
    media = ci_identity()
    if platform.machine() != 'x86_64':
        return dict(media=media, status='unavailable', reason='runner-is-not-x86-64')
    info = host_observation(Path('/proc/cpuinfo').read_text())
    if info['status'] == 'eligible':
        try:
            available = stat.S_ISCHR(Path('/dev/kvm').stat().st_mode) and os.access('/dev/kvm', os.R_OK | os.W_OK)
        except OSError:
            available = False
        if not available:
            info.update(status='unavailable', reason='existing-kvm-device-is-unavailable')
    return dict(info, media=media, host_is_github_runner=True,
                physical_machine_tested=False, accelerated_guest_tested=False)


def model_argument(profile):
    # Enforce is a QEMU validation option: unsupported named-model features
    # cause a refusal, instead of silently dropping bits or adding features.
    return MODELS[profile][0] + ',enforce=on'


def qmp_accepted(text):
    try:
        replies = [json.loads(line) for line in text.splitlines() if line.strip()]
    except ValueError:
        return False
    return (all(type(msg) is dict for msg in replies) and
            len([msg for msg in replies if 'QMP' in msg]) == 1 and
            not any('error' in msg for msg in replies) and
            any(msg.get('id') == 'accelerator' and msg.get('return') == {'enabled': True, 'present': True}
                for msg in replies))


def refused_extensions(text):
    # No QEMU paths, output, host details or raw CPUID dumps are exported.
    tokens=set(re.findall(r'CPUID\.[A-Za-z0-9.:_-]+\.([a-zA-Z0-9_-]+)\s+\[bit [0-9]+\]',text))
    return sorted(tokens & {'avx','fma','xsave','f16c','sse4a','sse4_1','sse4_2','rdtscp',
                    'fxsr-opt','misalignsse','osvw','monitor','x2apic','lahf-lm','3dnowprefetch',
                    'mmxext','pdpe1gb','svm','abm','lbrv','nrip-save','topoext','npt','vme'})


def model_preflight(profile, details=None):
    # CPUs remain paused. There is no disk, guest code, NIC or host device.
    commands = '\n'.join(json.dumps({'execute': name, 'id': key}) for name, key in (
        ('qmp_capabilities', 'capabilities'), ('query-kvm', 'accelerator'), ('quit', 'quit'))) + '\n'
    try:
        result = subprocess.run(
            ['qemu-system-x86_64', '-machine', 'q35,accel=kvm', '-cpu', model_argument(profile),
             '-m', '128', '-smp', '2', '-nodefaults', '-display', 'none', '-serial', 'none',
             '-monitor', 'none', '-nic', 'none', '-S', '-qmp', 'stdio'],
            input=commands, universal_newlines=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=25)
    except (OSError, subprocess.SubprocessError):
        return False
    if details is not None:
        details[profile]=dict(qemu_started=result.returncode == 0,query_kvm=qmp_accepted(result.stdout),
                              rejected_flags=refused_extensions(result.stderr))
    return result.returncode == 0 and qmp_accepted(result.stdout)


def preflight():
    info = host_gate()
    if info['status'] != 'eligible':
        return info
    details={}
    results = {profile: ('unavailable' if not info['model_native_flags'][profile] else
                         'eligible' if model_preflight(profile,details) else 'unavailable')
               for profile in MODELS}
    return dict(info, model_preflight=results, checks=details,
                status='eligible' if 'eligible' in results.values() else 'unavailable',
                reason='named-model-kvm-preflight')


def validate_guest(row, expected):
    per_cpu = row.get('flags_per_vcpu')
    require(type(per_cpu) is list and len(per_cpu) == 2, 'missing per-vCPU observations')
    for flags in per_cpu:
        require(type(flags) is list and all(type(f) is str and f in GUEST_FLAG_ALLOWLIST for f in flags) and
                len(flags) == len(set(flags)), 'invalid vCPU observations')
        observed = set(flags)
        require({'lm', 'xsave', 'sse2', 'pni', 'cx16', 'lahf_lm', 'nx'} <= observed and
                not GUEST_ABSENT & observed and
                all((flag in observed) == wanted for flag, wanted in expected.items()),
                'original named-model features not observed')
    require(row.get('xsave') is True and row.get('xsaveopt') is False,
            'original XSAVE/XSAVEOPT combination not observed')


def run_guest(media, out, profile, host_file):
    import tempfile
    sys.path.insert(0, str(VM27))
    import compat_probe as compat
    import run
    from update_fixture import appliance, identity
    from input_gui import pinyin

    media_identity = ci_identity()
    host = json.loads(host_file.read_text())
    current_host = host_gate()
    require(host.get('media') == media_identity and host.get('status') == 'eligible' and
            host.get('model_preflight', {}).get(profile) == 'eligible' and
            current_host.get('status') == 'eligible' and
            all(host.get(key) == current_host.get(key) for key in ('runner_cpu_vendor', 'runner_cpu_model')) and
            current_host['model_native_flags'][profile], 'unconfirmed AMD KVM runner')
    require(tuple(os.environ.get(key) for key in ('CANDIDATE_SHA', 'CANDIDATE_DIGEST', 'CANDIDATE_BYTES'))
            == CANDIDATE[1:], 'wrong candidate environment')
    build = json.loads((media / 'build.json').read_text())
    compat.check_rc2(build, os.environ)
    iso = run.verified_iso(media)
    cpu, firmware, memory = MODELS[profile]
    original = compat.AMD_MODELS[profile]
    amd = SimpleNamespace(cpu=cpu, adapter=original.adapter, family=original.family, features=original.features)
    expected = dict(zip(compat.AMD_FLAGS, amd.features))
    out.mkdir(exist_ok=False)
    shutil.copyfile(media / 'build.json', out / 'build.json')
    host_fields = {key: host[key] for key in ('runner_cpu_vendor', 'runner_cpu_model')}
    base = dict(media=media_identity, **host_fields, cpu_profile=cpu, profile=profile,
                firmware=firmware, memory_mib=memory, cores=2, executor='amd-host-kvm-cpuid-mask',
                physical_machine_tested=False, amd_graphics_hardware_tested=False,
                xsaveopt_added=False)

    def checkpoint(phase):
        write(out / 'checkpoint.json', dict(base, phase=phase))

    def configure(vm, name, args):
        compat.lab_identity(vm)
        require(name in PHASES and vm.memory == memory and vm.firmware == firmware and
                vm.compat_check == profile and not vm.extended and not vm.metrics and
                args[args.index('-nic') + 1] == 'none', 'unexpected CPU lab state')
        args[args.index('-smp') + 1] = '2'
        args[args.index('-cpu') + 1] = model_argument(profile)
        args[args.index('-machine') + 1] = 'q35,accel=kvm'
        if name == 'compat-hardware':
            args[args.index('-nic') + 1] = 'user,restrict=yes,model=virtio-net-pci,ipv6=off'
            args[args.index('-vga') + 1] = amd.adapter
            args.extend(['-smbios', 'type=1,manufacturer=QEMU,product=MingQACpu'])

    class KvmVM(run.VM):
        def boot(self, name, iso=None):
            checkpoint('boot-' + name)
            super().boot(name, iso)
            qmp = self.call('query-kvm')
            require(qmp == {'enabled': True, 'present': True}, 'unexpected runtime accelerator')
            write(out / f'compat-{name}-machine.json', dict(base, phase=name, query_kvm=qmp,
                  cpu_validation='enforce=on', adapter=amd.adapter if name == 'compat-hardware' else 'std',
                  network=self.proc.args[self.proc.args.index('-nic') + 1], build_id=build['build_id'],
                  cpu_argument=self.proc.args[self.proc.args.index('-cpu') + 1]))

    def stage(vm):
        # Same isolated guest fixture and DMI/Build guards as the ordinary
        # AMD matrix. A small wrapper adds per-vCPU negative flag evidence.
        identity(vm)
        with appliance(vm, False) as (g, _):
            def deploy(name, content):
                require(not g.exists(name) and not g.is_symlink(name), 'lab fixture collision')
                g.write(name, content.encode())
                g.chmod(0o644, name)

            def signal(unit, path, marker):
                deploy(unit + '.path', f'''[Unit]\nDescription=Observe disposable CPU probe progress
[Path]\nPathExists={path}\n''')
                deploy(unit + '.service', f'''[Unit]\nDescription=Signal disposable CPU probe progress
ConditionVirtualization=vm
[Service]\nType=oneshot\nRemainAfterExit=yes
ExecStart=/bin/sh -ec 'test "$(cat /sys/class/dmi/id/product_name)" = MingQACpu && echo {marker} >/dev/ttyS0'\n''')
                g.ln_s('../' + Path(unit).name + '.path',
                       '/etc/systemd/system/multi-user.target.wants/' + Path(unit).name + '.path')

            require(not g.exists(compat.RESULT) and not g.exists(compat.READY), 'previous CPU probe')
            deploy(compat.QABIN, (VM27 / 'compat_guest.py').read_text())
            wrapper = '/usr/lib/ming-os/compat-kvm-check.py'
            deploy(wrapper, (HERE / 'guest.py').read_text())
            deploy('/etc/xdg/autostart/ming-compat-check.desktop', f'''[Desktop Entry]
Type=Application\nOnlyShowIn=Ming;\nName=Ming KVM compatibility test
Exec=/usr/bin/python3 -IB {wrapper} --tcg\n''')
            signal(compat.UNIT, compat.RESULT, 'MING_CPU_OBSERVED')
            signal(compat.UNIT + '-video', compat.READY, 'MING_CPU_VIDEO_READY')

    def exercise(vm, secret):
        checkpoint('desktop-and-ime')
        run.desktop_checks(vm, 'compat-')
        pinyin(vm)
        run.normal_power(vm, 'shutdown')
        checkpoint('stage-isolated-observer')
        stage(vm)
        vm.boot('compat-hardware')
        run.signin(vm, secret, False)
        checkpoint('synthetic-video-observation')
        ready = b'MING_CPU_VIDEO_READY'
        done = b'MING_CPU_OBSERVED'
        deadline = time.monotonic() + 420
        marker = compat.observe_marker(vm, (ready, done), deadline)
        vm.capture('compat-video')
        observed_ready = marker == ready
        if observed_ready:
            marker = compat.observe_marker(vm, (done,), deadline)
        vm.capture('compat-after-video')
        size = vm.size
        if size == (1280, 800):
            run.normal_power(vm, 'shutdown')
        else:
            vm.call('system_powerdown')
            require(vm.proc.wait(timeout=120) == 0, 'ACPI shutdown failed')
        require(marker == done, 'no complete guest observation')
        checkpoint('validate-stopped-guest')
        with appliance(vm, True) as (g, _):
            require(g.is_file(compat.RESULT) and not g.is_symlink(compat.RESULT) and
                    g.filesize(compat.RESULT) < 4096, 'unexpected guest result')
            row = json.loads(g.read_file(compat.RESULT))
        require(set(row) <= GUEST_FIELDS and row.get('phase') in
                ('session', 'cpu', 'network', 'graphics', 'synthetic_media', 'firefox', 'done') and
                all(type(v) in (bool, int) for k, v in row.items() if k not in ('phase', 'flags_per_vcpu')) and
                ('flags_per_vcpu' not in row or (type(row['flags_per_vcpu']) is list and
                    len(row['flags_per_vcpu']) == 2 and all(type(flags) is list and
                    all(type(f) is str and f in GUEST_FLAG_ALLOWLIST for f in flags)
                    for flags in row['flags_per_vcpu']))), 'unexpected guest data')
        ime = json.loads((out / 'input-proof.json').read_text()).get('converted') == '网络'
        report = dict(base, **row, ime=ime, display=list(size), adapter=amd.adapter,
                      build_id=build['build_id'], qemu_version=subprocess.check_output(
                          ['qemu-system-x86_64', '--version'], universal_newlines=True, timeout=10).splitlines()[0],
                      desktop_apps_observed=['files', 'store', 'recorder', 'papyrus', 'settings', 'search', 'mingtea'],
                      installed_slot_identity_verified=True, normal_guest_shutdown=True, accepted=False,
                      private_network=True, first_boot_std=True, live_boot='default', installed_boot='default',
                      accelerator_confirmed_all_boots=True, physical_hardware_tested=False,
                      desktop_input_action='pinyin committed and opened Network Settings')
        write(out / 'compat.json', report)
        require(row.get('phase') == 'done' and row.get('cores') == 2 and row.get('sse2') is True,
                'guest observation incomplete')
        validate_guest(row, expected)
        compat.validate_amd(row, amd, memory, firmware)
        require(observed_ready and row.get('browser_window_closed') is True and type(row.get('browser_exit_code')) is int and
                row['browser_exit_code'] == 0 and row.get('browser_signal') == 0 and
                type(row.get('frames_lower_bound')) is int and row['frames_lower_bound'] >= 60 and
                row.get('private_dhcp') is True, 'synthetic playback or isolated DHCP failed')
        require(ime, 'input conversion failed')
        require(all((out / f'compat-{phase}-machine.json').is_file() for phase in PHASES),
                'missing runtime accelerator proof')
        report['accepted'] = True
        write(out / 'compat.json', report)
        checkpoint('accepted')
        (out / 'passed.txt').write_text('Original restricted Opteron model on AMD runner KVM passed.\n')

    # Keep the shared Calamares and screen verification entry point intact.
    # Patch only these two compatibility callbacks in this isolated process.
    with tempfile.TemporaryDirectory(prefix='ming27-', dir='/tmp') as tmp:
        vm = KvmVM(Path(tmp), out, firmware, memory)
        vm.compat_check = profile
        for flag in ('performance_check', 'resume_check', 'controls_check', 'player_check', 'input_check',
                     'storage_check', 'lightweight_check', 'interaction_check', 'layout_check', 'wifi_check',
                     'update_check', 'online_check', 'usb_check', 'metrics', 'extended'):
            setattr(vm, flag, False)
        try:
            with patch.object(compat, 'configure', configure), patch.object(compat, 'exercise', exercise):
                run.exercise(vm, iso, 1)
        finally:
            vm.stop()
    require((out / 'passed.txt').is_file(), 'missing compatibility acceptance')


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest='action')
    for action in ('host', 'preflight'):
        sub.add_parser(action).add_argument('out', type=Path)
    guest = sub.add_parser('run')
    guest.add_argument('media', type=Path)
    guest.add_argument('out', type=Path)
    guest.add_argument('profile', choices=tuple(MODELS))
    guest.add_argument('host', type=Path)
    args = parser.parse_args()
    if args.action is None:
        parser.error('an action is required')
    if args.action in ('host', 'preflight'):
        write(args.out, host_gate() if args.action == 'host' else preflight())
    else:
        run_guest(args.media.resolve(), args.out.resolve(), args.profile, args.host.resolve())


if __name__ == '__main__':
    main()
