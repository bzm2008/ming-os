"""Read-only original media, two real logins, only isolated QEMU HDA playback."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import sys
import tempfile
import time
import traceback
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / 'vm27'))
import ab_probe
import initial_owner
import run
from update_fixture import appliance, require
import match

OUT = Path('/home/runner/work/_temp/audiovm-results')
INSTALLED_LOGIN = '/usr/share/sounds/ming/login.wav'
OBSERVE_SECONDS = 12


def stage(vm, name):
    vm.report['stage'] = name
    temporary = OUT / 'report.tmp'
    temporary.write_text(json.dumps(vm.report, ensure_ascii=False, indent=2) + '\n')
    temporary.chmod(0o644)
    temporary.replace(OUT / 'report.json')
    print('Audio VM stage:', name, flush=True)


class AudioVM(run.VM):
    """Only add a recording HDA backend on the same verified installed boots."""
    def __init__(self, work, evidence):
        super().__init__(work, evidence, 'bios', 2048)
        self.recordings = {}
        self.phase = None

    def boot(self, name, iso=None):
        if name == 'live':
            require(iso is not None and not self.recordings, 'one original install only')
            return super().boot(name, iso)
        require(name in ('installed', 'restarted') and iso is None and name not in self.recordings
                and self.fresh_owner and self.firmware == 'bios' and self.memory == 2048
                and self.disk == self.work / 'disposable.qcow2' and not self.flags,
                'expected a single offline installed-system audio phase')
        if name == 'restarted':
            require(self.proc.poll() == 0 and 'installed' in self.recordings, 'reboot requires clean previous poweroff')
        self.phase = name
        recording = self.work / (name + '.wav')
        require(not recording.exists() and not recording.is_symlink(), 'existing audio capture')
        self.recordings[name] = dict(path=recording, started=time.monotonic(), checkpoints={})
        original_popen = run.subprocess.Popen
        expected = ['qemu-system-x86_64', '-machine', 'q35,accel=kvm', '-cpu', 'host', '-m', '2048',
                    '-smp', '4', '-vga', 'std', '-display', 'none', '-nic', 'none', '-no-reboot',
                    '-device', 'qemu-xhci', '-device', 'usb-tablet', '-qmp',
                    'unix:%s,server=on,wait=off' % self.monitor,
                    '-drive', 'file=%s,if=virtio,format=qcow2' % self.disk,
                    '-serial', 'file:%s/%s.serial' % (self.work, name), '-boot', 'order=c']
        audio = ['-audiodev', 'wav,id=mingcapture,path=%s,out.fixed-settings=on,out.frequency=32000,out.channels=2,out.format=s16' % recording,
                 '-device', 'intel-hda,id=minghda', '-device', 'hda-output,id=mingcodec,audiodev=mingcapture']

        def launch(args, *pos, **kw):
            require(args == expected and self.work.parent == Path('/tmp'), 'unmatched original QEMU launch')
            return original_popen(args[:-2] + audio + args[-2:], *pos, **kw)

        # The base class retains its QMP disk identity/readonly check and
        # normal boot sequencing. Intercept only its exact launch, not VM or
        # product commands, and verify the audio device is actually present.
        with patch.object(run.subprocess, 'Popen', launch):
            super().boot(name, iso)
        require(self.proc.args == expected[:-2] + audio + expected[-2:], 'unexpected QEMU arguments')
        peripherals = {row['name']: row['type'] for row in self.call('qom-list', path='/machine/peripheral')}
        require('hda' in peripherals.get('minghda', '').lower() and 'hda-output' in peripherals.get('mingcodec', '').lower(),
                'QEMU HDA playback devices not present')
        require(self.call('query-kvm')['enabled'] is True, 'not KVM')
        check = json.loads((self.out / (name + '-media.json')).read_bytes())
        require(check['network'] == 'none' and check['drives'] == [dict(name='disposable.qcow2', type='qcow2', readonly=False)],
                'installed recording media differs')
        self.report.setdefault('media', {})[name] = dict(network='none', single_disposable_disk=True,
                 kvm=True, hda=peripherals['minghda'], codec=peripherals['mingcodec'], output='wav',
                 format=dict(rate=32000, channels=2, sample_width=2), fixed_settings=True)
        stage(self, 'boot-' + name)

    def checkpoint(self, key):
        phase = self.recordings[self.phase]
        require(key not in phase['checkpoints'], 'repeated capture checkpoint')
        path = phase['path']
        require(not path.is_symlink(), 'unsafe audio recording')
        size = path.stat().st_size if path.is_file() else 0
        phase['checkpoints'][key] = dict(bytes=size, monotonic=round(time.monotonic()-phase['started'], 3))
        self.report.setdefault('checkpoints', {})[self.phase] = dict(phase['checkpoints'])
        stage(self, self.phase + '-' + key)


def installed_reference(vm, profile):
    """Only read the fixed asset from the freshly installed, stopped test guest."""
    with appliance(vm, True) as (g, identity):
        require(identity['source_commit'] == vm.report['build']['source_commit'], 'unmatched installed image')
        require(g.is_file(INSTALLED_LOGIN) and g.realpath(INSTALLED_LOGIN) == INSTALLED_LOGIN
                and 44 < g.filesize(INSTALLED_LOGIN) <= 4*1024**2, 'invalid installed WAV')
        info = g.lstatns(INSTALLED_LOGIN)
        require(info['st_uid'] == 0 and info['st_mode'] & 0o7777 == 0o644, 'unsafe installed audio permissions')
        value = g.read_file(INSTALLED_LOGIN)
        digest = hashlib.sha256(value).hexdigest()
        require(digest == profile['verified_installed'][INSTALLED_LOGIN.lstrip('/')], 'installed login WAV differs from image audit')
        reference = OUT / 'login-reference.wav'
        if reference.exists():
            require(reference.read_bytes() == value, 'login asset changed across cold boots')
        else:
            with reference.open('xb') as f:
                f.write(value)
        samples = match.pcm(reference, 1, 6)
        require(len(samples) > 0, 'empty original audio')
        vm.report['reference'] = dict(sha256=digest, bytes=len(value), frames=len(samples), matches_candidate_readback=True)
        return reference


def record_phase(vm, profile, image_name):
    name = vm.phase
    require(name in ('installed', 'restarted') and 'pre-pam' in vm.recordings[name]['checkpoints']
            and (vm.out / image_name).is_file(), 'no normal-login witness')
    shutil.copyfile(vm.out / image_name, OUT / (name + '-desktop.png'))
    vm.checkpoint('desktop')
    # Observe a settled normal desktop without changing volume, selecting an
    # audio source, launching a playback command, or generating a test sound.
    time.sleep(OBSERVE_SECONDS)
    vm.checkpoint('idle-end')
    run.normal_power(vm, 'shutdown')
    require(vm.proc.poll() == 0, 'unclean guest shutdown')
    for source, suffix in ((vm.out / 'shutdown-events.json', 'shutdown-events.json'),
                           (vm.out / (name + '-media.json'), 'media.json')):
        shutil.copyfile(source, OUT / (name + '-' + suffix))
    ref = installed_reference(vm, profile)
    capture = vm.recordings[name]
    require(capture['path'].is_file(), 'QEMU WAV capture missing')
    evidence = match.analyze(ref, capture['path'], capture['checkpoints']['pre-pam']['bytes'],
                             capture['checkpoints']['idle-end']['bytes'], OUT, name)
    evidence['idle_seconds'] = round(capture['checkpoints']['idle-end']['monotonic']-
                                      capture['checkpoints']['desktop']['monotonic'], 3)
    evidence['normal_pam_login'] = True
    evidence['cold_shutdown_verified'] = True
    vm.report.setdefault('captures', {})[name] = evidence
    stage(vm, name + '-analyzed')


def session(vm, secret, profile):
    require((vm.out / 'owner-handoff.json').is_file() and vm.phase == 'installed', 'owner handoff absent')
    record_phase(vm, profile, 'desktop.png')
    vm.boot('restarted')
    run.signin(vm, secret, False)
    record_phase(vm, profile, 'desktop-again.png')
    # Run both phases even if the first waveform fails. An absent cue is an
    # actual failed acceptance result, never replaced by direct CLI playback.
    require(set(vm.report['captures']) == {'installed', 'restarted'} and all(
        row['passed'] and row['match_count'] == 1 and row['idle_seconds'] >= OBSERVE_SECONDS
        for row in vm.report['captures'].values()), 'login cue match failed')
    vm.report['passed'] = True
    stage(vm, 'finished')


def preserve_unanalyzed(vm):
    """On failure retain short actual PCM or a bounded invalid-header witness."""
    for phase, value in vm.recordings.items():
        if phase in vm.report.get('captures', {}):
            continue
        path = value['path']
        result = dict(passed=False, analyzed=False, reason='incomplete capture phase')
        if path.is_file() and not path.is_symlink():
            result['recording_bytes'] = path.stat().st_size
            try:
                samples = match.pcm(path, 2, match.MAX_CAPTURE_SECONDS)
                result['pcm_frames'] = len(samples)
                result['recording_sha256'] = match.digest(path)
                if len(samples):
                    # Choose the strongest one-second peak in the actual
                    # capture; keep at most three seconds and preserve silence.
                    import numpy as np
                    block = match.RATE
                    energy = [float(np.mean(chunk.astype(np.float64)**2))
                              for chunk in (samples[i:i+block] for i in range(0, len(samples), block))]
                    index = max(range(len(energy)), key=energy.__getitem__)
                    start = max(0, (index-1) * block)
                    result['clips'] = [match.clip(OUT / (phase + '-failed.wav'), samples, start, start+3*block)]
                else:
                    result['clips'] = [match.clip(OUT / (phase + '-empty.wav'), samples, 0, 0)]
            except Exception as e:
                target = OUT / (phase + '-invalid-wav-prefix.bin')
                with path.open('rb') as captured, target.open('xb') as saved:
                    saved.write(captured.read(1024*1024))
                result['invalid_wav'] = type(e).__name__
                result['prefix'] = dict(file=target.name, bytes=target.stat().st_size, sha256=match.digest(target))
        vm.report.setdefault('captures', {})[phase] = result


def main():
    require(sys.flags.isolated and __debug__ and sys.platform == 'linux' and os.geteuid() == 0
            and os.environ.get('GITHUB_REF') == 'refs/heads/codex/ming-os-27-0-1'
            and os.environ.get('GITHUB_ACTIONS') == 'true' and os.environ.get('CI') == 'true'
            and os.environ.get('RUNNER_ENVIRONMENT') == 'github-hosted'
            and os.environ.get('GITHUB_REPOSITORY') == 'bzm2008/ming-os'
            and Path('/dev/kvm').is_char_device() and socket.if_nameindex() == [(1, 'lo')]
            and OUT.resolve() == OUT and not OUT.exists(), 'private CI only')
    request = (HERE / 'request').read_text().strip()
    require(re.fullmatch(r'[0-9]{7,14} [a-f0-9]{40} [a-f0-9]{64} [1-9][0-9]{9} [0-9]{2}', request),
            'invalid candidate pin')
    number, commit, digest, size, attempt = request.split()
    media = OUT.parent / 'media'
    os.environ['CANDIDATE_SHA'] = commit
    iso = run.verified_iso(media)
    record = json.loads((media / 'build.json').read_bytes())
    profile = json.loads((media / 'profile.json').read_bytes())
    require(initial_owner.detect(iso) and record['version'] == '27.0.1' and record['source_commit'] == commit
            and record['iso_size'] == int(size) and record['iso_sha256'] == digest
            and profile['run'] == int(number), 'not the exact fresh-owner candidate')
    require(re.fullmatch(r'[a-f0-9]{64}', profile['verified_installed'].get(INSTALLED_LOGIN.lstrip('/'), '')),
            'login asset was not verified in the image')
    OUT.mkdir()
    with tempfile.TemporaryDirectory(dir='/tmp', prefix='ming27-') as name:
        folder = Path(name)
        private = folder / 'private'
        private.mkdir(mode=0o700)
        shutil.copyfile(media / 'build.json', private / 'build.json')
        vm = AudioVM(folder, private)
        vm.report = dict(passed=False, build=record, image_run=number, qa_run=os.environ['GITHUB_RUN_ID'],
                         qa_sha=os.environ['GITHUB_SHA'], attempt=attempt, network='none',
                         physical_audio=False, normal_login_only=True, guest_preferences_modified=False,
                         personal_credentials=False, installed_asset_expected_sha256=profile['verified_installed'][INSTALLED_LOGIN.lstrip('/')])
        vm.ab_check = 'audio-login'
        vm.metrics = vm.extended = vm.observe_display = vm.interaction_check = False
        vm.performance_check = None
        original_inspect = initial_owner.inspect_screen

        def observed_screen(target_vm, setup, *args, **kwargs):
            original_inspect(target_vm, setup, *args, **kwargs)
            if not setup:
                # This is the real empty normal greeter gate, before the
                # existing run.signin types its private random test password.
                target_vm.checkpoint('pre-pam')

        stage(vm, 'install')
        def deadline(_signum, _frame):
            raise TimeoutError('bounded audio witness timed out')

        previous = signal.signal(signal.SIGALRM, deadline)
        signal.alarm(1020)
        try:
            with patch.object(initial_owner, 'inspect_screen', observed_screen), \
                    patch.object(ab_probe, 'exercise_apps', lambda guest, secret: session(guest, secret, profile)):
                run.exercise(vm, iso, 1)
            require(vm.report['passed'], 'incomplete audio acceptance')
        except Exception as error:
            vm.report['failure'] = dict(kind=type(error).__name__, lines=[(Path(item.filename).name, item.lineno)
                                       for item in traceback.extract_tb(error.__traceback__)[-8:]])
            try:
                vm.stop()
            finally:
                preserve_unanalyzed(vm)
                stage(vm, vm.report['stage'])
            raise SystemExit(1) from None
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, previous)
            vm.stop()


if __name__ == '__main__':
    main()
